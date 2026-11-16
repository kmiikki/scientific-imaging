#!/usr/bin/env python3
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PROGRAM_NAME = "camera-usb-windows-dshow-range.py"

POWERSHELL = r'''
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
        [MarshalAs(UnmanagedType.LPWStr)] string pszPropName,
        [In, Out, MarshalAs(UnmanagedType.Struct)] ref object pVar,
        IntPtr pErrorLog
    );

    [PreserveSig]
    int Write(
        [MarshalAs(UnmanagedType.LPWStr)] string pszPropName,
        [In, MarshalAs(UnmanagedType.Struct)] ref object pVar
    );
}

[ComImport]
[Guid("C6E13360-30AC-11D0-A18C-00A0C9118956")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAMVideoProcAmp
{
    [PreserveSig]
    int GetRange(
        int Property,
        out int pMin,
        out int pMax,
        out int pSteppingDelta,
        out int pDefault,
        out int pCapsFlags
    );

    [PreserveSig]
    int Set(int Property, int lValue, int Flags);

    [PreserveSig]
    int Get(int Property, out int lValue, out int Flags);
}

[ComImport]
[Guid("C6E13370-30AC-11D0-A18C-00A0C9118956")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAMCameraControl
{
    [PreserveSig]
    int GetRange(
        int Property,
        out int pMin,
        out int pMax,
        out int pSteppingDelta,
        out int pDefault,
        out int pCapsFlags
    );

    [PreserveSig]
    int Set(int Property, int lValue, int Flags);

    [PreserveSig]
    int Get(int Property, out int lValue, out int Flags);
}

public static class DShowRangeProbe
{
    static readonly Guid VideoInputDeviceCategory =
        new Guid("860BB310-5D01-11D0-BD3B-00A0C911CE86");

    static readonly Guid IPropertyBagGuid =
        new Guid("55272A00-42CB-11CE-8135-00AA004BB851");

    static readonly Guid IUnknownGuid =
        new Guid("00000000-0000-0000-C000-000000000046");

    static readonly string[] VideoProcAmpNames = new string[] {
        "Brightness", "Contrast", "Hue", "Saturation", "Sharpness",
        "Gamma", "ColorEnable", "WhiteBalance", "BacklightCompensation",
        "Gain"
    };

    static readonly string[] CameraControlNames = new string[] {
        "Pan", "Tilt", "Roll", "Zoom", "Exposure", "Iris", "Focus"
    };

    static string HrText(int hr)
    {
        return String.Format("0x{0:X8}", unchecked((uint)hr));
    }

    static string FlagsText(int flags)
    {
        string s = "";
        if ((flags & 0x1) != 0) s += "manual";
        if ((flags & 0x2) != 0) s += (s.Length > 0 ? "|auto" : "auto");
        if (s.Length == 0) s = String.Format("0x{0:X}", flags);
        return s;
    }

    static string ReadProperty(IMoniker moniker, string name)
    {
        object bagObject = null;
        IPropertyBag bag = null;
        try
        {
            Guid iid = IPropertyBagGuid;
            moniker.BindToStorage(null, null, ref iid, out bagObject);
            bag = (IPropertyBag)bagObject;

            object value = null;
            int hr = bag.Read(name, ref value, IntPtr.Zero);
            if (hr < 0 || value == null)
                return null;
            return value.ToString();
        }
        catch
        {
            return null;
        }
        finally
        {
        }
    }

    static void PrintVideoProcAmp(object filter)
    {
        IAMVideoProcAmp proc = filter as IAMVideoProcAmp;
        Console.WriteLine("  IAMVideoProcAmp");
        if (proc == null)
        {
            Console.WriteLine("    unavailable");
            return;
        }

        for (int property = 0; property < VideoProcAmpNames.Length; property++)
        {
            int min, max, step, def, caps;
            int hr = proc.GetRange(property, out min, out max, out step, out def, out caps);
            if (hr < 0)
                continue;

            int current, currentFlags;
            int getHr = proc.Get(property, out current, out currentFlags);

            string line = String.Format(
                "    {0,-24} min={1} max={2} step={3} default={4} caps={5}",
                VideoProcAmpNames[property], min, max, step, def, FlagsText(caps)
            );

            if (getHr >= 0)
                line += String.Format(
                    " current={0} current_flags={1}",
                    current, FlagsText(currentFlags)
                );
            else
                line += " current=<Get failed " + HrText(getHr) + ">";

            Console.WriteLine(line);
        }
    }

    static void PrintCameraControl(object filter)
    {
        IAMCameraControl ctl = filter as IAMCameraControl;
        Console.WriteLine("  IAMCameraControl");
        if (ctl == null)
        {
            Console.WriteLine("    unavailable");
            return;
        }

        for (int property = 0; property < CameraControlNames.Length; property++)
        {
            int min, max, step, def, caps;
            int hr = ctl.GetRange(property, out min, out max, out step, out def, out caps);
            if (hr < 0)
                continue;

            int current, currentFlags;
            int getHr = ctl.Get(property, out current, out currentFlags);

            string line = String.Format(
                "    {0,-24} min={1} max={2} step={3} default={4} caps={5}",
                CameraControlNames[property], min, max, step, def, FlagsText(caps)
            );

            if (getHr >= 0)
                line += String.Format(
                    " current={0} current_flags={1}",
                    current, FlagsText(currentFlags)
                );
            else
                line += " current=<Get failed " + HrText(getHr) + ">";

            Console.WriteLine(line);
        }
    }

    public static int Run()
    {
        ICreateDevEnum devEnum = null;
        IEnumMoniker enumMoniker = null;

        try
        {
            devEnum = (ICreateDevEnum)new CreateDevEnum();

            Guid category = VideoInputDeviceCategory;
            int hr = devEnum.CreateClassEnumerator(ref category, out enumMoniker, 0);

            if (hr == 1 || enumMoniker == null)
            {
                Console.WriteLine("No DirectShow video capture devices found.");
                return 0;
            }
            if (hr < 0)
            {
                Console.Error.WriteLine("CreateClassEnumerator failed: " + HrText(hr));
                return 2;
            }

            IMoniker[] monikers = new IMoniker[1];
            int index = 0;

            while (enumMoniker.Next(1, monikers, IntPtr.Zero) == 0)
            {
                IMoniker moniker = monikers[0];
                object filter = null;

                try
                {
                    string friendly = ReadProperty(moniker, "FriendlyName");
                    string devicePath = ReadProperty(moniker, "DevicePath");

                    Console.WriteLine(String.Format("[{0}] {1}", index, friendly ?? "<unknown>"));
                    if (!String.IsNullOrEmpty(devicePath))
                        Console.WriteLine("  DevicePath: " + devicePath);

                    Guid iid = IUnknownGuid;
                    moniker.BindToObject(null, null, ref iid, out filter);

                    PrintVideoProcAmp(filter);
                    PrintCameraControl(filter);
                    Console.WriteLine();
                }
                catch (Exception ex)
                {
                    Console.WriteLine(String.Format("[{0}] ERROR: {1}", index, ex.Message));
                    Console.WriteLine();
                }
                finally
                {
                    // Do not call FinalReleaseComObject here. DirectShow
                    // interfaces obtained from the same COM object can share
                    // RCW lifetime, and over-release disconnects later calls.
                }

                index++;
            }

            return 0;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex.ToString());
            return 1;
        }
        finally
        {
        }
    }
}
"@

Add-Type -TypeDefinition $source -Language CSharp
exit [DShowRangeProbe]::Run()
'''


def main() -> int:
    if sys.platform != "win32":
        print("ERROR: this program is intended for Windows.", file=sys.stderr)
        return 2

    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        print("ERROR: PowerShell was not found.", file=sys.stderr)
        return 2

    print(PROGRAM_NAME)
    print("-" * len(PROGRAM_NAME))
    print("Querying native DirectShow GetRange capabilities...")
    print("COM lifetime: managed by .NET RCW/GC (no FinalReleaseComObject).")
    print()

    temp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8-sig",
            suffix=".ps1",
            delete=False,
        ) as handle:
            handle.write(POWERSHELL)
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
