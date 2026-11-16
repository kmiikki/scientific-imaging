#!/usr/bin/env python3

import json
import shutil
import subprocess


POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
if not POWERSHELL:
    raise RuntimeError("PowerShell not found.")


PS = r'''
$ErrorActionPreference = "Stop"

$source = @"
using System;
using System.Collections.Generic;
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
}

[ComImport]
[Guid("C6E13360-30AC-11D0-A18C-00A0C9118956")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAMVideoProcAmp
{
    [PreserveSig]
    int GetRange(
        int property,
        out int min,
        out int max,
        out int step,
        out int def,
        out int caps
    );

    [PreserveSig]
    int Set(int property, int value, int flags);

    [PreserveSig]
    int Get(int property, out int value, out int flags);
}

[ComImport]
[Guid("C6E13370-30AC-11D0-A18C-00A0C9118956")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAMCameraControl
{
    [PreserveSig]
    int GetRange(
        int property,
        out int min,
        out int max,
        out int step,
        out int def,
        out int caps
    );

    [PreserveSig]
    int Set(int property, int value, int flags);

    [PreserveSig]
    int Get(int property, out int value, out int flags);
}

public class Item
{
    public string api;
    public int id;
    public string name;
    public bool supported;
    public int hr_range;
    public int hr_get;
    public int min;
    public int max;
    public int step;
    public int default_value;
    public int caps;
    public int current;
    public int current_flags;
}

public class DeviceResult
{
    public string name;
    public string device_path;
    public List<Item> items = new List<Item>();
}

public static class Probe
{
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

            moniker.BindToStorage(
                null, null, ref iid, out bagObject
            );

            IPropertyBag bag =
                (IPropertyBag)bagObject;

            object value = null;

            int hr = bag.Read(
                name, ref value, IntPtr.Zero
            );

            if (hr < 0 || value == null)
                return null;

            return value.ToString();
        }
        catch
        {
            return null;
        }
    }

    static readonly string[] VpaNames = new string[]
    {
        "brightness",               // 0
        "contrast",                 // 1
        "hue",                      // 2
        "saturation",               // 3
        "sharpness",                // 4
        "gamma",                    // 5
        "color_enable",             // 6
        "white_balance",            // 7
        "backlight_compensation",   // 8
        "gain",                     // 9
        "digital_multiplier",       // 10
        "digital_multiplier_limit", // 11
        "whitebalance_component",   // 12
        "powerline_frequency"       // 13
    };

    static readonly string[] CcNames = new string[]
    {
        "pan",                      // 0
        "tilt",                     // 1
        "roll",                     // 2
        "zoom",                     // 3
        "exposure",                 // 4
        "iris",                     // 5
        "focus",                    // 6
        "scanmode",                 // 7
        "privacy",                  // 8
        "pantilt",                  // 9
        "pan_relative",             // 10
        "tilt_relative",            // 11
        "roll_relative",            // 12
        "zoom_relative",            // 13
        "exposure_relative",        // 14
        "iris_relative",            // 15
        "focus_relative",           // 16
        "pantilt_relative",         // 17
        "focal_length",             // 18
        "auto_exposure_priority"    // 19
    };

    static Item ProbeVpa(
        IAMVideoProcAmp api,
        int id,
        string name
    )
    {
        Item item = new Item();
        item.api = "IAMVideoProcAmp";
        item.id = id;
        item.name = name;

        int min, max, step, def, caps;

        item.hr_range = api.GetRange(
            id,
            out min,
            out max,
            out step,
            out def,
            out caps
        );

        if (item.hr_range < 0)
            return item;

        item.supported = true;
        item.min = min;
        item.max = max;
        item.step = step;
        item.default_value = def;
        item.caps = caps;

        int current, flags;

        item.hr_get = api.Get(
            id,
            out current,
            out flags
        );

        if (item.hr_get >= 0)
        {
            item.current = current;
            item.current_flags = flags;
        }

        return item;
    }

    static Item ProbeCc(
        IAMCameraControl api,
        int id,
        string name
    )
    {
        Item item = new Item();
        item.api = "IAMCameraControl";
        item.id = id;
        item.name = name;

        int min, max, step, def, caps;

        item.hr_range = api.GetRange(
            id,
            out min,
            out max,
            out step,
            out def,
            out caps
        );

        if (item.hr_range < 0)
            return item;

        item.supported = true;
        item.min = min;
        item.max = max;
        item.step = step;
        item.default_value = def;
        item.caps = caps;

        int current, flags;

        item.hr_get = api.Get(
            id,
            out current,
            out flags
        );

        if (item.hr_get >= 0)
        {
            item.current = current;
            item.current_flags = flags;
        }

        return item;
    }

    public static DeviceResult[] Run()
    {
        var results =
            new List<DeviceResult>();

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
            return results.ToArray();

        IMoniker[] monikers =
            new IMoniker[1];

        while (
            enumMoniker.Next(
                1,
                monikers,
                IntPtr.Zero
            ) == 0
        )
        {
            IMoniker moniker =
                monikers[0];

            object filter = null;

            try
            {
                DeviceResult result =
                    new DeviceResult();

                result.name =
                    ReadProperty(
                        moniker,
                        "FriendlyName"
                    );

                result.device_path =
                    ReadProperty(
                        moniker,
                        "DevicePath"
                    );

                Guid iid =
                    IUnknownGuid;

                moniker.BindToObject(
                    null,
                    null,
                    ref iid,
                    out filter
                );

                IAMVideoProcAmp vpa =
                    filter as IAMVideoProcAmp;

                if (vpa != null)
                {
                    for (
                        int i = 0;
                        i < VpaNames.Length;
                        i++
                    )
                    {
                        result.items.Add(
                            ProbeVpa(
                                vpa,
                                i,
                                VpaNames[i]
                            )
                        );
                    }
                }

                IAMCameraControl cc =
                    filter as IAMCameraControl;

                if (cc != null)
                {
                    for (
                        int i = 0;
                        i < CcNames.Length;
                        i++
                    )
                    {
                        result.items.Add(
                            ProbeCc(
                                cc,
                                i,
                                CcNames[i]
                            )
                        );
                    }
                }

                results.Add(result);
            }
            catch
            {
                // Read-only diagnostic:
                // ignore broken filters.
            }
        }

        return results.ToArray();
    }
}
"@

Add-Type -TypeDefinition $source -Language CSharp

[Probe]::Run() |
    ConvertTo-Json -Depth 8
'''


result = subprocess.run(
    [
        POWERSHELL,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        PS,
    ],
    text=True,
    encoding="utf-8",
    errors="replace",
    capture_output=True,
    timeout=30,
)

if result.returncode != 0:
    print(result.stderr)
    raise SystemExit(result.returncode)

data = json.loads(result.stdout)

if isinstance(data, dict):
    data = [data]

for device in data:
    name = device.get("name", "")
    path = device.get("device_path", "")

    if (
        "045e" not in path.lower()
        or "0772" not in path.lower()
    ):
        continue

    print()
    print("=" * 70)
    print(name)
    print(path)
    print("=" * 70)

    for item in device.get("items", []):
        if not item.get("supported"):
            continue

        print(
            f"{item['api']:18s} "
            f"id={item['id']:2d} "
            f"{item['name']:28s} "
            f"range={item['min']}..{item['max']} "
            f"step={item['step']} "
            f"default={item['default_value']} "
            f"current={item['current']} "
            f"caps=0x{item['caps']:X} "
            f"flags=0x{item['current_flags']:X}"
        )