#!/usr/bin/env python3
"""Windows helpers for USB/UVC camera static capture modes.

This module is deliberately small. It complements camera_usb.py on Windows
without changing the Linux/V4L2 implementation. Capture-mode discovery uses
FFmpeg's DirectShow device interface when FFmpeg is available.

No camera stream is opened and OpenCV is not required.
"""

from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
from typing import Any

WINDOWS_HELPER_API = 7


_MODE_LINE_RE = re.compile(
    r"(?P<kind>pixel_format|vcodec)=(?P<format>[^\s]+).*?"
    r"min\s+s=(?P<min_w>\d+)x(?P<min_h>\d+)\s+fps=(?P<min_fps>[0-9.]+)"
    r".*?max\s+s=(?P<max_w>\d+)x(?P<max_h>\d+)\s+fps=(?P<max_fps>[0-9.]+)",
    re.I,
)

# Some FFmpeg builds/devices print a single size/fps tuple rather than min/max.
_SINGLE_MODE_RE = re.compile(
    r"(?P<kind>pixel_format|vcodec)=(?P<format>[^\s]+).*?"
    r"(?:^|\s)s=(?P<w>\d+)x(?P<h>\d+)\s+fps=(?P<fps>[0-9.]+)",
    re.I,
)

_DSHOW_DEVICE_NAME_RE = re.compile(r'\"(?P<name>.+?)\"\s+\((?P<kind>video|audio)\)\s*$', re.I)
_DSHOW_ALT_NAME_RE = re.compile(r'Alternative name\s+\"(?P<name>.+?)\"\s*$', re.I)
_USB_KEY_RE = re.compile(r"^(?P<vid>[0-9a-fA-F]{4}):(?P<pid>[0-9a-fA-F]{4})$")
_ALT_USB_ID_RE = re.compile(r"vid_(?P<vid>[0-9a-fA-F]{4})&pid_(?P<pid>[0-9a-fA-F]{4})(?:&mi_(?P<mi>[0-9a-fA-F]{2}))?", re.I)


def _run(argv: list[str], *, timeout: float = 8.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            argv,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _pixel_format(kind: str, raw: str) -> str:
    """Normalize common DirectShow/FFmpeg format names to camera_usb.py names."""

    value = raw.strip().lower()
    if kind.lower() == "vcodec":
        return {
            "mjpeg": "MJPG",
            "mjpg": "MJPG",
            "h264": "H264",
        }.get(value, value.upper())

    return {
        "yuyv422": "YUYV",
        "yuy2": "YUYV",
        "uyvy422": "UYVY",
        "nv12": "NV12",
    }.get(value, value.upper())


def _add_mode(
    modes: dict[tuple[str, int, int], dict[str, Any]],
    *,
    pixel_format: str,
    width: int,
    height: int,
    fps: float,
) -> None:
    if width <= 0 or height <= 0 or fps <= 0:
        return
    key = (pixel_format, width, height)
    mode = modes.setdefault(
        key,
        {
            "pixel_format": pixel_format,
            "description": "DirectShow",
            "width": width,
            "height": height,
            "fps": [],
        },
    )
    if fps not in mode["fps"]:
        mode["fps"].append(fps)


def _parse_dshow_devices(text: str) -> list[dict[str, str]]:
    """Parse FFmpeg DirectShow video devices and their alternative names."""

    devices: list[dict[str, str]] = []
    current: dict[str, str] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()

        device_match = _DSHOW_DEVICE_NAME_RE.search(line)
        if device_match is not None:
            if device_match.group("kind").casefold() == "video":
                current = {
                    "name": device_match.group("name"),
                    "index": len(devices),
                }
                devices.append(current)
            else:
                # Do not let a following audio Alternative name overwrite the
                # most recently seen video device.
                current = None
            continue

        alt_match = _DSHOW_ALT_NAME_RE.search(line)
        if alt_match is not None and current is not None:
            current["alternative_name"] = alt_match.group("name")

    return devices



def _normalized_device_name(value: str) -> str:
    """Normalize PnP/DirectShow display names for best-effort fallback matching."""

    text = value.casefold()
    text = text.replace("®", "").replace("™", "")
    text = re.sub(r"\(tm\)", "", text, flags=re.I)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())

def _directshow_device(camera: dict[str, Any], ffmpeg: str) -> dict[str, str] | None:
    """Resolve one Windows PnP camera to an FFmpeg DirectShow video device.

    Composite camera modules may expose RGB and IR functions with the same
    VID:PID but different USB interface numbers (MI_00, MI_02, ...).  When the
    PnP discovery supplied an interface number, require VID:PID:MI to match the
    DirectShow alternative name.  This prevents an IR camera from being mapped
    accidentally to the RGB DirectShow device.
    """

    key = str(camera.get("key") or "").strip()
    match = _USB_KEY_RE.fullmatch(key)
    if match is None:
        return None

    vid = match.group("vid").lower()
    pid = match.group("pid").lower()
    wanted_mi = str(camera.get("usb_interface") or "").strip().lower() or None

    result = _run(
        [
            ffmpeg,
            "-hide_banner",
            "-list_devices",
            "true",
            "-f",
            "dshow",
            "-i",
            "dummy",
        ]
    )
    if result is None:
        return None

    devices = _parse_dshow_devices(result.stdout + "\n" + result.stderr)

    id_matches: list[dict[str, str]] = []
    for device in devices:
        alt = str(device.get("alternative_name") or "")
        alt_match = _ALT_USB_ID_RE.search(alt)
        if alt_match is None:
            continue
        if alt_match.group("vid").lower() != vid or alt_match.group("pid").lower() != pid:
            continue
        alt_mi = alt_match.group("mi")
        alt_mi = alt_mi.lower() if alt_mi else None
        if wanted_mi is not None and alt_mi != wanted_mi:
            continue
        id_matches.append(device)

    if len(id_matches) == 1:
        return id_matches[0]

    # If PnP had no interface number, VID:PID is safe only when it identifies
    # exactly one DirectShow video device.  Never guess among duplicates.
    if wanted_mi is None and len(id_matches) == 1:
        return id_matches[0]

    # Friendly-name fallback is allowed only when it yields one exact normalized
    # DirectShow display name.  This can recover unusual non-composite devices,
    # but an "HP IR Camera" will not silently become "HP HD Camera".
    friendly = _normalized_device_name(str(camera.get("name") or ""))
    if friendly:
        name_matches = [
            device
            for device in devices
            if _normalized_device_name(str(device.get("name") or "")) == friendly
        ]
        if len(name_matches) == 1:
            return name_matches[0]

    return None


def _parse_dshow_modes(text: str) -> list[dict[str, Any]]:
    """Parse FFmpeg DirectShow mode listings into camera_usb.py's mode schema.

    DirectShow often reports a min/max pair on each line. We retain both
    endpoints when they differ. This intentionally avoids inventing synthetic
    intermediate modes that the device did not explicitly report.
    """

    modes: dict[tuple[str, int, int], dict[str, Any]] = {}

    for raw_line in text.splitlines():
        match = _MODE_LINE_RE.search(raw_line)
        if match is not None:
            fmt = _pixel_format(match.group("kind"), match.group("format"))
            endpoints = (
                (
                    int(match.group("min_w")),
                    int(match.group("min_h")),
                    float(match.group("min_fps")),
                ),
                (
                    int(match.group("max_w")),
                    int(match.group("max_h")),
                    float(match.group("max_fps")),
                ),
            )
            for width, height, fps in endpoints:
                _add_mode(
                    modes,
                    pixel_format=fmt,
                    width=width,
                    height=height,
                    fps=fps,
                )
            continue

        match = _SINGLE_MODE_RE.search(raw_line)
        if match is not None:
            _add_mode(
                modes,
                pixel_format=_pixel_format(match.group("kind"), match.group("format")),
                width=int(match.group("w")),
                height=int(match.group("h")),
                fps=float(match.group("fps")),
            )

    out = list(modes.values())
    for mode in out:
        mode["fps"].sort()
    out.sort(
        key=lambda mode: (
            int(mode.get("width", 0)) * int(mode.get("height", 0)),
            int(mode.get("width", 0)),
            int(mode.get("height", 0)),
            str(mode.get("pixel_format", "")),
        ),
        reverse=True,
    )
    return out


def get_modes(camera: dict[str, Any]) -> list[dict[str, Any]]:
    """Return DirectShow capture modes for a discovered Windows camera.

    The PowerShell PnP camera is resolved to FFmpeg DirectShow by matching the
    camera VID:PID against DirectShow's alternative device name. The resolved
    alternative name is then used for ``-list_options true`` so duplicate or
    differently formatted friendly names do not cause ambiguity.

    If FFmpeg is unavailable, the device cannot be resolved, or the output
    cannot be parsed, an empty list is returned so callers can retain their
    explicit --width/--height fallback.
    """

    ffmpeg = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    if ffmpeg is None:
        return []

    device = _directshow_device(camera, ffmpeg)
    if device is None:
        return []

    # Use FFmpeg's DirectShow display name for the options query.  The PnP
    # alternative name is used to resolve the physical device, but some Windows
    # builds are more reliable when -list_options is addressed by display name.
    dshow_name = str(device.get("name") or device.get("alternative_name") or "").strip()
    if not dshow_name:
        return []

    result = _run(
        [
            ffmpeg,
            "-hide_banner",
            "-f",
            "dshow",
            "-list_options",
            "true",
            "-i",
            f"video={dshow_name}",
        ]
    )
    if result is None:
        return []

    # FFmpeg commonly exits non-zero after printing DirectShow options because
    # no actual output stream was requested. Parse both streams regardless.
    return _parse_dshow_modes(result.stdout + "\n" + result.stderr)


def get_capture_target(camera: dict[str, Any]) -> dict[str, Any] | None:
    """Return the OpenCV DirectShow capture target for a Windows camera.

    The camera is first resolved to FFmpeg's DirectShow video-device list by
    VID:PID.  The resulting position in that *video-only* list is used as the
    OpenCV DirectShow device index.  This deliberately does not use the
    PowerShell/PnP list index because PnP may contain camera-class devices that
    DirectShow does not expose as video capture sources (for example an IR
    camera).

    This is a best-effort mapping based on DirectShow enumeration order.  The
    caller should still verify that the requested mode was actually accepted.
    """

    ffmpeg = shutil.which("ffmpeg") or shutil.which("ffmpeg.exe")
    if ffmpeg is None:
        return None

    device = _directshow_device(camera, ffmpeg)
    if device is None:
        return None

    try:
        index = int(device["index"])
    except (KeyError, TypeError, ValueError):
        return None

    return {
        "backend": "dshow",
        "index": index,
        "name": str(device.get("name") or ""),
        "alternative_name": str(device.get("alternative_name") or ""),
    }


def probe_opencv_controls(camera: dict[str, Any], *, warmup_frames: int = 5) -> dict[str, Any]:
    """Read OpenCV/DirectShow camera properties without changing them.

    This is intentionally diagnostic and read-only.  OpenCV property values are
    backend/device specific; callers must not assume Linux/V4L2 units.
    """

    target = get_capture_target(camera)
    if target is None or target.get("backend") != "dshow":
        return {
            "available": False,
            "reason": "no DirectShow capture target",
        }

    try:
        import cv2
    except ImportError:
        return {
            "available": False,
            "reason": "OpenCV (cv2) is not installed",
        }

    index = target.get("index")
    if index is None:
        return {
            "available": False,
            "reason": "DirectShow capture index is unavailable",
        }

    cap = cv2.VideoCapture(int(index), cv2.CAP_DSHOW)
    if not cap.isOpened():
        cap.release()
        return {
            "available": False,
            "reason": f"unable to open DirectShow index {index}",
            "target": target,
        }

    try:
        # Let the driver/backend settle before reading properties.  Failure to
        # obtain a frame does not invalidate property probing by itself.
        frames_read = 0
        for _ in range(max(0, int(warmup_frames))):
            ok, _frame = cap.read()
            if ok:
                frames_read += 1

        properties = (
            ("auto_exposure", "CAP_PROP_AUTO_EXPOSURE"),
            ("exposure", "CAP_PROP_EXPOSURE"),
            ("gain", "CAP_PROP_GAIN"),
            ("auto_wb", "CAP_PROP_AUTO_WB"),
            ("wb_temperature", "CAP_PROP_WB_TEMPERATURE"),
            ("brightness", "CAP_PROP_BRIGHTNESS"),
            ("contrast", "CAP_PROP_CONTRAST"),
            ("saturation", "CAP_PROP_SATURATION"),
            ("hue", "CAP_PROP_HUE"),
            ("sharpness", "CAP_PROP_SHARPNESS"),
            ("gamma", "CAP_PROP_GAMMA"),
            ("focus", "CAP_PROP_FOCUS"),
            ("autofocus", "CAP_PROP_AUTOFOCUS"),
        )

        values: dict[str, dict[str, Any]] = {}
        for logical_name, cv_name in properties:
            prop_id = getattr(cv2, cv_name, None)
            if prop_id is None:
                values[logical_name] = {
                    "opencv_property": cv_name,
                    "supported_by_opencv": False,
                    "value": None,
                }
                continue

            try:
                value = float(cap.get(prop_id))
            except Exception as exc:  # diagnostic path: preserve the failure
                values[logical_name] = {
                    "opencv_property": cv_name,
                    "supported_by_opencv": True,
                    "value": None,
                    "error": str(exc),
                }
            else:
                values[logical_name] = {
                    "opencv_property": cv_name,
                    "supported_by_opencv": True,
                    "value": value,
                }

        return {
            "available": True,
            "target": target,
            "backend_id": int(round(cap.get(cv2.CAP_PROP_BACKEND)))
            if hasattr(cv2, "CAP_PROP_BACKEND")
            else None,
            "backend_name": cap.getBackendName() if hasattr(cap, "getBackendName") else None,
            "frames_read": frames_read,
            "capture": {
                "width": int(round(cap.get(cv2.CAP_PROP_FRAME_WIDTH))),
                "height": int(round(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))),
                "fps": float(cap.get(cv2.CAP_PROP_FPS)),
            },
            "properties": values,
        }
    finally:
        cap.release()



# ---------------------------------------------------------------------------
# Native DirectShow control capabilities
# ---------------------------------------------------------------------------

_DSHOW_CAPABILITY_CACHE: list[dict[str, Any]] | None = None

_DSHOW_CAPABILITY_PS = r"""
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

    [PreserveSig]
    int Write(
        [MarshalAs(UnmanagedType.LPWStr)] string name,
        [In, MarshalAs(UnmanagedType.Struct)] ref object value
    );
}

[ComImport]
[Guid("C6E13360-30AC-11D0-A18C-00A0C9118956")]
[InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
interface IAMVideoProcAmp
{
    [PreserveSig]
    int GetRange(int property, out int min, out int max, out int step,
                 out int def, out int caps);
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
    int GetRange(int property, out int min, out int max, out int step,
                 out int def, out int caps);
    [PreserveSig]
    int Set(int property, int value, int flags);
    [PreserveSig]
    int Get(int property, out int value, out int flags);
}

public class ControlRange
{
    public bool supported;
    public int min;
    public int max;
    public int step;
    public int default_value;
    public int caps;
    public int current;
    public int current_flags;
}

public class CameraCaps
{
    public string name;
    public string device_path;
    public Dictionary<string, ControlRange> video_proc_amp =
        new Dictionary<string, ControlRange>();
    public Dictionary<string, ControlRange> camera_control =
        new Dictionary<string, ControlRange>();
}

public static class DShowCaps
{
    static readonly Guid VideoInputDeviceCategory =
        new Guid("860BB310-5D01-11D0-BD3B-00A0C911CE86");
    static readonly Guid IPropertyBagGuid =
        new Guid("55272A00-42CB-11CE-8135-00AA004BB851");
    static readonly Guid IUnknownGuid =
        new Guid("00000000-0000-0000-C000-000000000046");

    static readonly string[] VideoProcAmpNames = new string[] {
        "brightness", "contrast", "hue", "saturation", "sharpness",
        "gamma", "color_enable", "white_balance",
        "backlight_compensation", "gain"
    };

    static readonly string[] CameraControlNames = new string[] {
        "pan", "tilt", "roll", "zoom", "exposure", "iris", "focus"
    };

    static string ReadProperty(IMoniker moniker, string name)
    {
        object bagObject = null;
        try
        {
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

    static ControlRange VpaRange(IAMVideoProcAmp api, int property)
    {
        int min, max, step, def, caps;
        int hr = api.GetRange(property, out min, out max, out step, out def, out caps);
        if (hr < 0) return null;

        int current = 0, currentFlags = 0;
        api.Get(property, out current, out currentFlags);

        return new ControlRange {
            supported = true, min = min, max = max, step = step,
            default_value = def, caps = caps,
            current = current, current_flags = currentFlags
        };
    }

    static ControlRange CcRange(IAMCameraControl api, int property)
    {
        int min, max, step, def, caps;
        int hr = api.GetRange(property, out min, out max, out step, out def, out caps);
        if (hr < 0) return null;

        int current = 0, currentFlags = 0;
        api.Get(property, out current, out currentFlags);

        return new ControlRange {
            supported = true, min = min, max = max, step = step,
            default_value = def, caps = caps,
            current = current, current_flags = currentFlags
        };
    }

    public static CameraCaps[] Query()
    {
        var result = new List<CameraCaps>();
        ICreateDevEnum devEnum = (ICreateDevEnum)new CreateDevEnum();
        IEnumMoniker enumMoniker;

        Guid category = VideoInputDeviceCategory;
        int hr = devEnum.CreateClassEnumerator(ref category, out enumMoniker, 0);
        if (hr == 1 || enumMoniker == null)
            return result.ToArray();
        if (hr < 0)
            Marshal.ThrowExceptionForHR(hr);

        IMoniker[] monikers = new IMoniker[1];
        while (enumMoniker.Next(1, monikers, IntPtr.Zero) == 0)
        {
            IMoniker moniker = monikers[0];
            object filter = null;
            try
            {
                var item = new CameraCaps();
                item.name = ReadProperty(moniker, "FriendlyName");
                item.device_path = ReadProperty(moniker, "DevicePath");

                Guid iid = IUnknownGuid;
                moniker.BindToObject(null, null, ref iid, out filter);

                IAMVideoProcAmp vpa = filter as IAMVideoProcAmp;
                if (vpa != null)
                {
                    for (int i = 0; i < VideoProcAmpNames.Length; i++)
                    {
                        ControlRange r = VpaRange(vpa, i);
                        if (r != null)
                            item.video_proc_amp[VideoProcAmpNames[i]] = r;
                    }
                }

                IAMCameraControl cc = filter as IAMCameraControl;
                if (cc != null)
                {
                    for (int i = 0; i < CameraControlNames.Length; i++)
                    {
                        ControlRange r = CcRange(cc, i);
                        if (r != null)
                            item.camera_control[CameraControlNames[i]] = r;
                    }
                }

                result.Add(item);
            }
            catch
            {
                // Ignore a broken capture filter and continue enumeration.
            }
        }

        return result.ToArray();
    }
}
"@

Add-Type -TypeDefinition $source -Language CSharp
[DShowCaps]::Query() | ConvertTo-Json -Depth 8 -Compress
"""


def _query_directshow_capabilities() -> list[dict[str, Any]]:
    """Query native DirectShow GetRange metadata for all capture filters."""

    global _DSHOW_CAPABILITY_CACHE
    if _DSHOW_CAPABILITY_CACHE is not None:
        return _DSHOW_CAPABILITY_CACHE

    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        _DSHOW_CAPABILITY_CACHE = []
        return _DSHOW_CAPABILITY_CACHE

    result = _run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            _DSHOW_CAPABILITY_PS,
        ],
        timeout=15.0,
    )
    if result is None or result.returncode != 0 or not result.stdout.strip():
        _DSHOW_CAPABILITY_CACHE = []
        return _DSHOW_CAPABILITY_CACHE

    try:
        parsed = json.loads(result.stdout)
    except json.JSONDecodeError:
        _DSHOW_CAPABILITY_CACHE = []
        return _DSHOW_CAPABILITY_CACHE

    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        parsed = []

    _DSHOW_CAPABILITY_CACHE = [
        item for item in parsed if isinstance(item, dict)
    ]
    return _DSHOW_CAPABILITY_CACHE


def _camera_usb_identity(camera: dict[str, Any]) -> tuple[str | None, str | None, str | None]:
    key = str(camera.get("key") or "")
    match = _USB_KEY_RE.match(key)
    vid = match.group("vid").lower() if match else None
    pid = match.group("pid").lower() if match else None
    mi = str(camera.get("usb_interface") or "").lower() or None
    return vid, pid, mi


def get_control_capabilities(camera: dict[str, Any]) -> dict[str, Any]:
    """Return native DirectShow control capabilities for one discovered camera.

    The result uses common logical names.  Missing keys mean unsupported.
    """

    vid, pid, mi = _camera_usb_identity(camera)
    if vid is None or pid is None:
        return {}

    selected: dict[str, Any] | None = None

    for item in _query_directshow_capabilities():
        device_path = str(item.get("device_path") or "")
        match = _ALT_USB_ID_RE.search(device_path)
        if not match:
            continue
        if match.group("vid").lower() != vid or match.group("pid").lower() != pid:
            continue
        item_mi = (match.group("mi") or "").lower() or None
        if mi is not None and item_mi is not None and item_mi != mi:
            continue
        selected = item
        break

    if selected is None:
        return {}

    vpa = selected.get("video_proc_amp") or {}
    cc = selected.get("camera_control") or {}

    result: dict[str, Any] = {
        "device_name": selected.get("name"),
        "device_path": selected.get("device_path"),
    }

    if isinstance(vpa, dict):
        if isinstance(vpa.get("white_balance"), dict):
            result["white_balance_temperature"] = dict(vpa["white_balance"])
        if isinstance(vpa.get("gain"), dict):
            result["gain"] = dict(vpa["gain"])
        for key in (
            "brightness", "contrast", "hue", "saturation", "sharpness",
            "gamma", "backlight_compensation",
        ):
            if isinstance(vpa.get(key), dict):
                result[key] = dict(vpa[key])

    if isinstance(cc, dict):
        if isinstance(cc.get("exposure"), dict):
            result["exposure"] = dict(cc["exposure"])
        if isinstance(cc.get("focus"), dict):
            result["focus"] = dict(cc["focus"])
        for key in ("pan", "tilt", "roll", "zoom", "iris"):
            if isinstance(cc.get(key), dict):
                result[key] = dict(cc[key])

    return result





# ---------------------------------------------------------------------------
# Native DirectShow exposure mode control
# ---------------------------------------------------------------------------

_NATIVE_EXPOSURE_PS = r"""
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

public static class NativeExposure
{
    const int Exposure = 4;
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
        catch { return null; }
    }

    static bool PathMatches(string actual, string wanted)
    {
        if (String.IsNullOrEmpty(actual) || String.IsNullOrEmpty(wanted))
            return false;
        return actual.Equals(wanted, StringComparison.OrdinalIgnoreCase);
    }

    public static int Run(string wantedPath, string mode, int raw,
                          out int value, out int flags)
    {
        value = 0;
        flags = 0;

        ICreateDevEnum devEnum = (ICreateDevEnum)new CreateDevEnum();
        IEnumMoniker enumMoniker;
        Guid category = VideoInputDeviceCategory;
        int hr = devEnum.CreateClassEnumerator(ref category, out enumMoniker, 0);
        if (hr == 1 || enumMoniker == null) return unchecked((int)0x80070490);
        if (hr < 0) return hr;

        IMoniker[] monikers = new IMoniker[1];
        while (enumMoniker.Next(1, monikers, IntPtr.Zero) == 0)
        {
            IMoniker moniker = monikers[0];
            string path = ReadProperty(moniker, "DevicePath") ?? "";
            if (!PathMatches(path, wantedPath))
                continue;

            object filter;
            Guid iid = IUnknownGuid;
            moniker.BindToObject(null, null, ref iid, out filter);
            IAMCameraControl cc = filter as IAMCameraControl;
            if (cc == null) return unchecked((int)0x80004002);

            int beforeValue, beforeFlags;
            hr = cc.Get(Exposure, out beforeValue, out beforeFlags);
            if (hr < 0) return hr;

            if (mode == "read")
            {
                value = beforeValue;
                flags = beforeFlags;
                return 0;
            }

            int setFlags = mode == "manual" ? Manual : Auto;
            int setValue = mode == "manual" ? raw : beforeValue;

            hr = cc.Set(Exposure, setValue, setFlags);
            if (hr < 0) return hr;

            return cc.Get(Exposure, out value, out flags);
        }

        return unchecked((int)0x80070490);
    }
}
"@

Add-Type -TypeDefinition $source -Language CSharp

$value = 0
$flags = 0
$hr = [NativeExposure]::Run("__DEVICE_PATH__", "__MODE__", __RAW__,
                            [ref]$value, [ref]$flags)

[pscustomobject]@{
    hr = $hr
    value = $value
    flags = $flags
} | ConvertTo-Json -Compress
"""


def _native_exposure(
    capabilities: dict[str, Any],
    *,
    mode: str,
    raw: int = 0,
) -> dict[str, int]:
    """Read/set IAMCameraControl exposure value + auto/manual flags."""

    if mode not in {"read", "manual", "auto"}:
        raise ValueError(f"invalid native exposure mode: {mode}")

    device_path = str(capabilities.get("device_path") or "")
    if not device_path:
        raise RuntimeError("DirectShow device path is unavailable.")

    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        raise RuntimeError("PowerShell is unavailable.")

    escaped_path = device_path.replace('"', '""')
    script = (
        _NATIVE_EXPOSURE_PS
        .replace("__DEVICE_PATH__", escaped_path)
        .replace("__MODE__", mode)
        .replace("__RAW__", str(int(raw)))
    )

    result = _run(
        [
            powershell,
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            script,
        ],
        timeout=15.0,
    )
    if result is None or result.returncode != 0 or not result.stdout.strip():
        detail = ""
        if result is not None and result.stderr.strip():
            detail = f": {result.stderr.strip()}"
        raise RuntimeError(f"native DirectShow exposure operation failed{detail}")

    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            "native DirectShow exposure operation returned invalid data"
        ) from exc

    hr = int(data.get("hr", -1))
    if hr != 0:
        raise RuntimeError(
            f"native DirectShow exposure operation failed with HRESULT "
            f"0x{hr & 0xFFFFFFFF:08X}"
        )

    return {
        "raw": int(data["value"]),
        "flags": int(data["flags"]),
    }


def get_native_exposure(
    capabilities: dict[str, Any],
) -> dict[str, Any]:
    result = _native_exposure(capabilities, mode="read")
    return {
        **result,
        "manual": bool(result["flags"] & 0x1),
        "auto": bool(result["flags"] & 0x2),
    }


def set_native_exposure_manual(
    capabilities: dict[str, Any],
    raw: int,
) -> dict[str, Any]:
    result = _native_exposure(capabilities, mode="manual", raw=raw)
    if result["raw"] != int(raw) or not (result["flags"] & 0x1):
        raise RuntimeError(
            f"DirectShow manual exposure did not stick: requested raw {raw}, "
            f"readback raw {result['raw']}, flags=0x{result['flags']:X}"
        )
    return {
        **result,
        "manual": True,
        "auto": bool(result["flags"] & 0x2),
    }


def set_native_exposure_auto(
    capabilities: dict[str, Any],
) -> dict[str, Any]:
    result = _native_exposure(capabilities, mode="auto")
    if not (result["flags"] & 0x2):
        raise RuntimeError(
            f"DirectShow automatic exposure did not stick: "
            f"flags=0x{result['flags']:X}"
        )
    return {
        **result,
        "manual": bool(result["flags"] & 0x1),
        "auto": True,
    }


# ---------------------------------------------------------------------------
# OpenCV/DirectShow runtime controls
# ---------------------------------------------------------------------------

def exposure_raw_to_ms(raw_value: float) -> float:
    """Convert DirectShow/OpenCV logarithmic exposure value to milliseconds."""
    return 1000.0 * (2.0 ** float(raw_value))


def exposure_ms_to_raw(exposure_ms: float) -> int:
    """Quantize milliseconds to the nearest integer DirectShow exposure step."""
    value = float(exposure_ms)
    if not value > 0:
        raise ValueError("exposure_ms must be positive")
    raw = math.log2(value / 1000.0)
    return int(math.floor(raw + 0.5))


def read_runtime_controls(
    cap,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Read Windows controls from the already-open DirectShow stream."""

    import cv2

    def read(prop_name: str) -> float | None:
        prop_id = getattr(cv2, prop_name, None)
        if prop_id is None:
            return None
        try:
            return float(cap.get(prop_id))
        except Exception:
            return None

    exposure_raw = read("CAP_PROP_EXPOSURE")
    exposure_ms = None
    exposure_supported = bool(
        capabilities and isinstance(capabilities.get("exposure"), dict)
    )
    if exposure_raw is not None and exposure_supported:
        # DirectShow exposure values are logarithmic and negative values,
        # including -1, are valid control values.  Do not use -1 as an
        # unsupported sentinel when native GetRange reports the control.
        exposure_ms = exposure_raw_to_ms(exposure_raw)

    gain = None
    if capabilities and "gain" in capabilities:
        raw_gain = read("CAP_PROP_GAIN")
        if raw_gain is not None and raw_gain != -1:
            gain = raw_gain

    auto_wb = read("CAP_PROP_AUTO_WB")
    wb_temperature = read("CAP_PROP_WB_TEMPERATURE")

    return {
        "exposure_raw": exposure_raw,
        "exposure_ms": exposure_ms,
        "gain_raw": gain,
        "auto_wb": auto_wb,
        "wb_temperature": wb_temperature,
        "auto_exposure": None,
    }


def set_exposure_ms(
    cap,
    exposure_ms: float,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Set exposure and explicitly force IAMCameraControl manual mode."""

    import cv2

    raw = exposure_ms_to_raw(exposure_ms)

    # OpenCV's DirectShow exposure write can leave (or switch) the camera in
    # automatic exposure mode.  Therefore write the raw value first and force
    # IAMCameraControl manual mode *afterwards* using the same raw value.
    accepted = bool(cap.set(cv2.CAP_PROP_EXPOSURE, float(raw)))
    actual_raw = float(cap.get(cv2.CAP_PROP_EXPOSURE))
    if not accepted or actual_raw != float(raw):
        raise RuntimeError(
            f"DirectShow exposure write failed: requested raw {raw}, "
            f"set()={accepted}, readback={actual_raw:g}"
        )

    native = None
    if capabilities is not None:
        native = set_native_exposure_manual(capabilities, raw)
        if native["raw"] != raw or not native["manual"]:
            raise RuntimeError(
                "DirectShow exposure could not be locked to manual mode: "
                f"requested raw {raw}, native raw {native['raw']}, "
                f"flags=0x{native['flags']:X}"
            )

        # Re-read through OpenCV only after the native manual-mode write.
        actual_raw = float(cap.get(cv2.CAP_PROP_EXPOSURE))
        if actual_raw != float(raw):
            raise RuntimeError(
                f"Exposure mode is manual but OpenCV readback changed: "
                f"requested raw {raw}, readback={actual_raw:g}"
            )

    return {
        "requested_ms": float(exposure_ms),
        "raw": raw,
        "actual_ms": exposure_raw_to_ms(actual_raw),
        "native": native,
    }


def set_auto_white_balance(cap, enabled: bool) -> bool:
    """Enable or disable DirectShow automatic white balance with readback."""

    import cv2

    requested = 1.0 if enabled else 0.0
    accepted = bool(cap.set(cv2.CAP_PROP_AUTO_WB, requested))
    actual = float(cap.get(cv2.CAP_PROP_AUTO_WB))
    if not accepted or actual != requested:
        raise RuntimeError(
            f"DirectShow auto white-balance write failed: requested "
            f"{int(requested)}, set()={accepted}, readback={actual:g}"
        )
    return bool(actual)


def set_white_balance_temperature(cap, kelvin: int) -> int:
    """Disable AWB and set white-balance temperature in kelvin."""

    import cv2

    set_auto_white_balance(cap, False)
    requested = int(kelvin)
    accepted = bool(cap.set(cv2.CAP_PROP_WB_TEMPERATURE, float(requested)))
    actual = float(cap.get(cv2.CAP_PROP_WB_TEMPERATURE))
    if not accepted or int(round(actual)) != requested:
        raise RuntimeError(
            f"DirectShow white-balance temperature write failed: requested "
            f"{requested} K, set()={accepted}, readback={actual:g}"
        )
    return int(round(actual))


def set_gain(
    cap,
    gain: float,
    capabilities: dict[str, Any] | None = None,
) -> float:
    """Set gain when native DirectShow capability metadata reports support."""

    import cv2

    info = (capabilities or {}).get("gain")
    if not isinstance(info, dict):
        raise RuntimeError(
            "Gain control is not available for this camera through "
            "DirectShow."
        )

    # IAMVideoProcAmp flags: 0x1 = Manual, 0x2 = Auto.
    # A numeric CAP_PROP_GAIN write/readback does not prove that the gain
    # is manually lockable. HP HD Camera, for example, advertises 0..4
    # but exposes gain as auto-only and remains in auto mode after an
    # explicit native Manual request.
    caps = int(info.get("caps", 0))
    if not (caps & 0x1):
        raise RuntimeError(
            "Gain control exists, but this camera exposes gain as "
            "automatic-only through DirectShow; fixed gain is unavailable."
        )

    requested = float(gain)
    minimum = float(info.get("min", requested))
    maximum = float(info.get("max", requested))
    step = float(info.get("step", 1) or 1)

    if requested < minimum or requested > maximum:
        raise RuntimeError(
            f"Gain {requested:g} is outside the DirectShow range "
            f"{minimum:g}..{maximum:g}."
        )

    # Require alignment with the driver-advertised step.
    steps = round((requested - minimum) / step)
    aligned = minimum + steps * step
    if abs(aligned - requested) > 1e-9:
        raise RuntimeError(
            f"Gain {requested:g} is not aligned to DirectShow step {step:g}."
        )

    accepted = bool(cap.set(cv2.CAP_PROP_GAIN, requested))
    actual = float(cap.get(cv2.CAP_PROP_GAIN))
    if not accepted or actual != requested:
        raise RuntimeError(
            f"DirectShow gain write failed: requested {requested:g}, "
            f"set()={accepted}, readback={actual:g}"
        )
    return actual


_DSHOW_SET_CAMERA_CONTROL_PS = r"""
$ErrorActionPreference = "Stop"
$DevicePath = $env:CAMERA_DSHOW_DEVICE_PATH
$Property = [int]$env:CAMERA_DSHOW_PROPERTY
$Flags = [int]$env:CAMERA_DSHOW_FLAGS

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

public static class NativeCameraControlSetter
{
    static readonly Guid VideoInputDeviceCategory =
        new Guid("860BB310-5D01-11D0-BD3B-00A0C911CE86");
    static readonly Guid IPropertyBagGuid =
        new Guid("55272A00-42CB-11CE-8135-00AA004BB851");
    static readonly Guid IUnknownGuid =
        new Guid("00000000-0000-0000-C000-000000000046");

    static string ReadProperty(IMoniker moniker, string name)
    {
        object bagObject = null;
        Guid iid = IPropertyBagGuid;
        moniker.BindToStorage(null, null, ref iid, out bagObject);
        IPropertyBag bag = (IPropertyBag)bagObject;
        object value = null;
        int hr = bag.Read(name, ref value, IntPtr.Zero);
        if (hr < 0 || value == null) return null;
        return value.ToString();
    }

    public static string SetByDevicePath(
        string wantedPath,
        int property,
        int flags
    )
    {
        ICreateDevEnum devEnum = (ICreateDevEnum)new CreateDevEnum();
        IEnumMoniker enumMoniker;
        Guid category = VideoInputDeviceCategory;
        int hr = devEnum.CreateClassEnumerator(ref category, out enumMoniker, 0);
        if (hr == 1 || enumMoniker == null)
            throw new Exception("No DirectShow video capture devices found.");
        if (hr < 0) Marshal.ThrowExceptionForHR(hr);

        IMoniker[] monikers = new IMoniker[1];
        while (enumMoniker.Next(1, monikers, IntPtr.Zero) == 0)
        {
            IMoniker moniker = monikers[0];
            string path = null;
            try { path = ReadProperty(moniker, "DevicePath"); }
            catch { }

            if (!String.Equals(path, wantedPath, StringComparison.OrdinalIgnoreCase))
                continue;

            object filter;
            Guid iid = IUnknownGuid;
            moniker.BindToObject(null, null, ref iid, out filter);

            IAMCameraControl control = filter as IAMCameraControl;
            if (control == null)
                throw new Exception("IAMCameraControl is unavailable.");

            int current, currentFlags;
            hr = control.Get(property, out current, out currentFlags);
            if (hr < 0) Marshal.ThrowExceptionForHR(hr);

            hr = control.Set(property, current, flags);
            if (hr < 0) Marshal.ThrowExceptionForHR(hr);

            int verifyValue, verifyFlags;
            hr = control.Get(property, out verifyValue, out verifyFlags);
            if (hr < 0) Marshal.ThrowExceptionForHR(hr);

            return String.Format(
                "{{\"value\":{0},\"flags\":{1}}}",
                verifyValue, verifyFlags
            );
        }

        throw new Exception("Matching DirectShow camera was not found.");
    }
}
"@

Add-Type -TypeDefinition $source -Language CSharp
[NativeCameraControlSetter]::SetByDevicePath($DevicePath, $Property, $Flags)
"""


def _set_native_camera_control_flags(
    camera: dict[str, Any],
    *,
    property_id: int,
    flags: int,
) -> dict[str, Any]:
    """Set IAMCameraControl flags through native DirectShow.

    Used where OpenCV does not provide trustworthy mode readback, notably
    automatic/manual exposure on DirectShow.
    """

    capabilities = get_control_capabilities(camera)
    device_path = capabilities.get("device_path")
    if not device_path:
        raise RuntimeError("DirectShow device path is unavailable.")

    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        raise RuntimeError("PowerShell was not found.")

    try:
        env = os.environ.copy()
        env["CAMERA_DSHOW_DEVICE_PATH"] = str(device_path)
        env["CAMERA_DSHOW_PROPERTY"] = str(int(property_id))
        env["CAMERA_DSHOW_FLAGS"] = str(int(flags))
        result = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-Command",
                _DSHOW_SET_CAMERA_CONTROL_PS,
            ],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=15.0,
            check=False,
            env=env,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"DirectShow native control write failed: {exc}") from exc

    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(
            "DirectShow native control write failed"
            + (f": {detail}" if detail else ".")
        )

    output = result.stdout.strip().splitlines()
    payload = output[-1].strip() if output else ""
    try:
        parsed = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise RuntimeError(
            f"DirectShow native control returned invalid data: {payload!r}"
        ) from exc
    return parsed


def set_auto_exposure(camera: dict[str, Any], enabled: bool) -> bool:
    """Set DirectShow exposure mode using IAMCameraControl flags.

    CameraControl_Flags_Manual = 0x1
    CameraControl_Flags_Auto   = 0x2
    """

    capabilities = get_control_capabilities(camera)
    if not isinstance(capabilities.get("exposure"), dict):
        raise RuntimeError(
            "Exposure control is not available for this camera through DirectShow."
        )

    requested_flags = 0x2 if enabled else 0x1
    result = _set_native_camera_control_flags(
        camera,
        property_id=4,  # CameraControl_Exposure
        flags=requested_flags,
    )
    actual_flags = int(result.get("flags", 0))
    if not (actual_flags & requested_flags):
        raise RuntimeError(
            f"DirectShow exposure mode write did not stick: flags={actual_flags}"
        )
    return bool(actual_flags & 0x2)
