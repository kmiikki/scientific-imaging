#!/usr/bin/env python3

import json
import shutil
import subprocess
import textwrap


POWERSHELL = shutil.which("powershell") or shutil.which("pwsh")
if not POWERSHELL:
    raise RuntimeError("PowerShell not found.")


VID = "045e"
PID = "0772"

XU_GUID = "c987a729-59d3-4569-8467-ff0849fc19e8"

# From bmControls = 00 fd 30 00
SELECTORS = [9, 11, 12, 13, 14, 15, 16, 21, 22]


ps = rf'''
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

public class ProbeResult
{{
    public int node_id;
    public int selector;
    public int size_hr;
    public int size;
    public int get_hr;
    public int returned;
    public string hex;
}}

public class DeviceResult
{{
    public string name;
    public string device_path;
    public List<ProbeResult> results = new List<ProbeResult>();
}}

public static class XuProbe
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

    static readonly int[] Selectors =
        new int[] {{ {", ".join(str(x) for x in SELECTORS)} }};

    static string ReadProperty(IMoniker moniker, string name)
    {{
        try
        {{
            object bagObject;
            Guid iid = IPropertyBagGuid;

            moniker.BindToStorage(
                null,
                null,
                ref iid,
                out bagObject
            );

            IPropertyBag bag = (IPropertyBag)bagObject;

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

    static string Hex(byte[] data, int length)
    {{
        if (data == null || length <= 0)
            return "";

        int n = Math.Min(length, data.Length);

        string[] parts = new string[n];

        for (int i = 0; i < n; i++)
            parts[i] = data[i].ToString("X2");

        return String.Join(" ", parts);
    }}

    static ProbeResult Query(
        IKsControl ks,
        int nodeId,
        int selector
    )
    {{
        ProbeResult result = new ProbeResult();

        result.node_id = nodeId;
        result.selector = selector;

        KSP_NODE prop = new KSP_NODE();

        prop.Property.Set = XuGuid;
        prop.Property.Id = (UInt32)selector;
        prop.Property.Flags =
            KSPROPERTY_TYPE_GET |
            KSPROPERTY_TYPE_TOPOLOGY;

        prop.NodeId = (UInt32)nodeId;
        prop.Reserved = 0;

        int propSize = Marshal.SizeOf(typeof(KSP_NODE));

        IntPtr pProp = Marshal.AllocHGlobal(propSize);

        try
        {{
            Marshal.StructureToPtr(
                prop,
                pProp,
                false
            );

            int needed;

            // First call: ask for required value size.
            int hr = ks.KsProperty(
                pProp,
                propSize,
                IntPtr.Zero,
                0,
                out needed
            );

            result.size_hr = hr;
            result.size = needed;

            if (needed <= 0 || needed > 4096)
                return result;

            IntPtr pData =
                Marshal.AllocHGlobal(needed);

            try
            {{
                for (int i = 0; i < needed; i++)
                    Marshal.WriteByte(pData, i, 0);

                int returned;

                hr = ks.KsProperty(
                    pProp,
                    propSize,
                    pData,
                    needed,
                    out returned
                );

                result.get_hr = hr;
                result.returned = returned;

                if (hr >= 0 && returned > 0)
                {{
                    byte[] data =
                        new byte[returned];

                    Marshal.Copy(
                        pData,
                        data,
                        0,
                        returned
                    );

                    result.hex =
                        Hex(data, returned);
                }}
            }}
            finally
            {{
                Marshal.FreeHGlobal(pData);
            }}

            return result;
        }}
        finally
        {{
            Marshal.FreeHGlobal(pProp);
        }}
    }}

    public static DeviceResult[] Run()
    {{
        var output =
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
            return output.ToArray();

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
            IMoniker moniker =
                monikers[0];

            object filter = null;

            try
            {{
                string name =
                    ReadProperty(
                        moniker,
                        "FriendlyName"
                    );

                string path =
                    ReadProperty(
                        moniker,
                        "DevicePath"
                    );

                if (
                    path == null ||
                    path.IndexOf(
                        "vid_{VID}&pid_{PID}",
                        StringComparison.OrdinalIgnoreCase
                    ) < 0
                )
                    continue;

                Guid iid =
                    IUnknownGuid;

                moniker.BindToObject(
                    null,
                    null,
                    ref iid,
                    out filter
                );

                IKsControl ks =
                    filter as IKsControl;

                if (ks == null)
                    continue;

                DeviceResult device =
                    new DeviceResult();

                device.name = name;
                device.device_path = path;

                // We do not assume the DirectShow topology NodeId.
                // Scan a small read-only range.
                for (int node = 0; node < 32; node++)
                {{
                    foreach (int selector in Selectors)
                    {{
                        ProbeResult r =
                            Query(
                                ks,
                                node,
                                selector
                            );

                        // Preserve only responses that look meaningful:
                        // non-zero required size, successful GET,
                        // or an explicit value.
                        if (
                            r.size > 0 ||
                            r.get_hr >= 0 ||
                            !String.IsNullOrEmpty(r.hex)
                        )
                        {{
                            device.results.Add(r);
                        }}
                    }}
                }}

                output.Add(device);
            }}
            catch
            {{
                // Read-only diagnostic:
                // skip unusable filters.
            }}
        }}

        return output.ToArray();
    }}
}}
"@

Add-Type -TypeDefinition $source -Language CSharp

[XuProbe]::Run() |
    ConvertTo-Json -Depth 8
'''


result = subprocess.run(
    [
        POWERSHELL,
        "-NoProfile",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        ps,
    ],
    text=True,
    encoding="utf-8",
    errors="replace",
    capture_output=True,
    timeout=60,
)

if result.returncode != 0:
    print(result.stderr)
    raise SystemExit(result.returncode)

text = result.stdout.strip()

if not text:
    raise RuntimeError("Probe returned no output.")

data = json.loads(text)

if isinstance(data, dict):
    data = [data]

print("Microsoft LifeCam Studio XU value probe")
print("=" * 72)
print(f"XU GUID: {XU_GUID}")
print(f"Selectors: {SELECTORS}")
print("Mode: READ ONLY")
print()

found = 0

for device in data:
    print(device.get("name", ""))
    print(device.get("device_path", ""))
    print()

    results = device.get("results") or []

    if not results:
        print("No readable XU properties found.")
        continue

    for item in results:
        found += 1

        print(
            f"node={item.get('node_id'):2d}  "
            f"selector={item.get('selector'):2d}  "
            f"size={item.get('size')}  "
            f"size_hr=0x{item.get('size_hr', 0) & 0xffffffff:08X}  "
            f"get_hr=0x{item.get('get_hr', 0) & 0xffffffff:08X}  "
            f"returned={item.get('returned')}  "
            f"value={item.get('hex') or ''}"
        )

print()
print(f"Readable candidates: {found}")

with open(
    "lifecam-xu-values.json",
    "w",
    encoding="utf-8",
) as f:
    json.dump(
        data,
        f,
        indent=2,
    )

print("Saved: lifecam-xu-values.json")