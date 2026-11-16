#!/usr/bin/env python3
"""Best-effort USB/UVC camera discovery and static capabilities.

Linux is the primary implementation. It uses udevadm/sysfs and v4l2-ctl when
available, but never opens a capture stream. Windows support is deliberately
best-effort: PowerShell PnP discovery is used when available. Missing helper
programs simply reduce the amount of metadata/capability information returned.

This module has no OpenCV dependency and no Python v4l2 dependency.
"""

from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any


_CTRL_RE = re.compile(
    r"^\s*([A-Za-z0-9_]+)\s+0x[0-9a-fA-F]+\s+\(([^)]+)\)\s*:\s*(.*)$"
)
_KV_RE = re.compile(r"\b(min|max|step|default|value)=(-?\d+)\b")
_VALUE_LABEL_RE = re.compile(r"\bvalue=(-?\d+)\s+\(([^)]+)\)")
_MENU_ITEM_RE = re.compile(r"^\s*(-?\d+):\s*(.+?)\s*$")
_USB_ID_RE = re.compile(r"VID_([0-9A-Fa-f]{4}).*PID_([0-9A-Fa-f]{4})")
_USB_MI_RE = re.compile(r"(?:^|&)MI_([0-9A-Fa-f]{2})(?:&|\\|$)", re.I)
_FORMAT_RE = re.compile(r"^\s*\[(\d+)\]:\s*'([^']+)'(?:\s*\((.*)\))?\s*$")
_SIZE_DISCRETE_RE = re.compile(r"^\s*Size:\s*Discrete\s+(\d+)x(\d+)\s*$", re.I)
_SIZE_OTHER_RE = re.compile(r"^\s*Size:\s*(Continuous|Stepwise)\s+(.+)$", re.I)
_INTERVAL_FPS_RE = re.compile(
    r"^\s*Interval:\s*Discrete\s+[^()]*\(([0-9]+(?:\.[0-9]+)?)\s*fps\)\s*$",
    re.I,
)


def _run(argv: list[str], *, timeout: float = 3.0) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(
            argv,
            text=True,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _parse_v4l2_device_caps(text: str) -> set[str]:
    """Extract the human-readable ``Device Caps`` entries from ``v4l2-ctl -D``."""

    caps: set[str] = set()
    in_device_caps = False
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped.startswith("Device Caps"):
            in_device_caps = True
            continue
        if not in_device_caps:
            continue
        if not stripped:
            if caps:
                break
            continue
        # Capability names are indented lines without key/value punctuation.
        # Stop if another structured field begins.
        if ":" in stripped:
            break
        caps.add(stripped)
    return caps


def _linux_capture_node(device: str) -> bool:
    """Return True only for a normal image/video capture node.

    UVC devices often expose an additional ``Metadata Capture`` /dev/videoN
    node.  ``--list-formats-ext`` alone is not a reliable discriminator on all
    drivers, so the node's own ``Device Caps`` are checked first.  No stream is
    opened.
    """

    if shutil.which("v4l2-ctl") is None:
        return False

    info = _run(["v4l2-ctl", "-D", "-d", device])
    if info is not None and info.returncode == 0:
        caps = _parse_v4l2_device_caps(info.stdout + "\n" + info.stderr)
        if caps:
            return any(
                cap in caps
                for cap in (
                    "Video Capture",
                    "Video Capture Multiplanar",
                )
            )

    # Fallback for unusual drivers lacking a useful Device Caps section.
    result = _run(["v4l2-ctl", "-d", device, "--list-formats-ext"])
    if result is None or result.returncode != 0:
        return False
    return any(
        "width" in mode and "height" in mode
        for mode in _parse_v4l2_modes(result.stdout)
    )


def _udev_properties(device: str) -> dict[str, str]:
    if shutil.which("udevadm") is None:
        return {}
    result = _run(["udevadm", "info", "--query=property", f"--name={device}"])
    if result is None or result.returncode != 0:
        return {}
    props: dict[str, str] = {}
    for raw in result.stdout.splitlines():
        if "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        props[key] = value
    return props


def _by_id_for(device: str) -> str | None:
    target = Path(device)
    by_id = Path("/dev/v4l/by-id")
    if not by_id.is_dir():
        return None
    try:
        resolved_target = target.resolve()
    except OSError:
        return None
    for link in sorted(by_id.iterdir()):
        try:
            if link.resolve() == resolved_target and "video-index0" in link.name:
                return str(link)
        except OSError:
            continue
    return None


def _physical_identity(camera: dict[str, Any]) -> tuple[str, str]:
    """Return a best-effort physical-unit identity for de-duplication."""

    key = str(camera.get("key") or "")
    serial = camera.get("serial")
    if serial:
        return key, f"serial:{serial}"

    path = str(camera.get("path") or "")
    if path:
        # ID_PATH commonly ends with the USB interface, e.g. :1.0.  Different
        # V4L2 functions of the same physical camera should collapse together,
        # while cameras on different USB ports stay separate.
        physical_path = re.sub(r":\d+\.\d+$", "", path)
        return key, f"path:{physical_path}"

    return key, f"device:{camera.get('device') or ''}"


def _candidate_score(camera: dict[str, Any]) -> tuple[int, int]:
    """Prefer stable index0/by-id nodes if one physical camera has >1 capture node."""

    by_id = str(camera.get("by_id") or "")
    device = str(camera.get("device") or "")
    index0 = 1 if "video-index0" in by_id else 0
    try:
        devnum = int(re.search(r"(\d+)$", device).group(1)) if re.search(r"(\d+)$", device) else 999999
    except (AttributeError, ValueError):
        devnum = 999999
    return index0, -devnum


def _dedupe_physical_cameras(cameras: list[dict[str, Any]]) -> list[dict[str, Any]]:
    selected: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []
    for camera in cameras:
        ident = _physical_identity(camera)
        if ident not in selected:
            selected[ident] = camera
            order.append(ident)
            continue
        if _candidate_score(camera) > _candidate_score(selected[ident]):
            selected[ident] = camera
    return [selected[ident] for ident in order]


def _linux_discover() -> list[dict[str, Any]]:
    cameras: list[dict[str, Any]] = []
    for node in sorted(Path("/dev").glob("video*")):
        device = str(node)
        if not _linux_capture_node(device):
            continue
        props = _udev_properties(device)
        vid = props.get("ID_VENDOR_ID", "").lower()
        pid = props.get("ID_MODEL_ID", "").lower()
        if not re.fullmatch(r"[0-9a-f]{4}", vid) or not re.fullmatch(r"[0-9a-f]{4}", pid):
            continue
        key = f"{vid}:{pid}"
        name = (
            props.get("ID_V4L_PRODUCT")
            or props.get("ID_MODEL_FROM_DATABASE")
            or props.get("ID_MODEL")
            or key
        ).replace("_", " ")
        cameras.append(
            {
                "key": key,
                "name": name,
                "device": device,
                "serial": props.get("ID_SERIAL_SHORT") or None,
                "path": props.get("ID_PATH") or None,
                "by_id": _by_id_for(device),
            }
        )
    return _dedupe_physical_cameras(cameras)


def _windows_discover() -> list[dict[str, Any]]:
    """Best-effort Windows PnP discovery without opening a camera stream."""

    powershell = shutil.which("powershell") or shutil.which("pwsh")
    if powershell is None:
        return []
    script = (
        "Get-PnpDevice -PresentOnly | "
        "Where-Object {($_.Class -eq 'Camera' -or $_.Class -eq 'Image') -and "
        "$_.InstanceId -match 'VID_[0-9A-Fa-f]{4}.*PID_[0-9A-Fa-f]{4}'} | "
        "Select-Object FriendlyName,InstanceId | ConvertTo-Json -Compress"
    )
    result = _run([powershell, "-NoProfile", "-Command", script], timeout=6.0)
    if result is None or result.returncode != 0 or not result.stdout.strip():
        return []

    import json

    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return []
    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        return []

    cameras: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in payload:
        if not isinstance(item, dict):
            continue
        instance = str(item.get("InstanceId") or "")
        match = _USB_ID_RE.search(instance)
        if match is None:
            continue
        key = f"{match.group(1).lower()}:{match.group(2).lower()}"
        name = str(item.get("FriendlyName") or key)
        mi_match = _USB_MI_RE.search(instance)
        usb_interface = mi_match.group(1).lower() if mi_match is not None else None
        marker = (key, instance.casefold())
        if marker in seen:
            continue
        seen.add(marker)
        cameras.append(
            {
                "key": key,
                "name": name,
                "device": None,
                "serial": None,
                "path": None,
                "by_id": None,
                # Preserve Windows' PnP identity.  VID:PID alone is not
                # sufficient for composite camera devices whose RGB and IR
                # functions share the same USB product ID.
                "instance_id": instance or None,
                "usb_interface": usb_interface,
            }
        )
    return cameras


def discover_cameras() -> list[dict[str, Any]]:
    """Return physical USB cameras without starting capture."""

    if sys.platform.startswith("linux"):
        return _linux_discover()
    if sys.platform == "win32":
        return _windows_discover()
    return []


def _parse_v4l2_controls(text: str) -> dict[str, dict[str, Any]]:
    controls: dict[str, dict[str, Any]] = {}
    current_name: str | None = None

    for line in text.splitlines():
        match = _CTRL_RE.match(line)
        if match is not None:
            name, ctrl_type, tail = match.groups()
            info: dict[str, Any] = {"type": ctrl_type.strip()}
            for key, value in _KV_RE.findall(tail):
                info[key] = int(value)

            value_label = _VALUE_LABEL_RE.search(tail)
            if value_label:
                info["value_label"] = value_label.group(2).strip()

            flags: list[str] = []
            if "inactive" in tail:
                flags.append("inactive")
            if flags:
                info["flags"] = flags

            controls[name] = info
            current_name = name
            continue

        menu_item = _MENU_ITEM_RE.match(line)
        if menu_item is not None and current_name is not None:
            current = controls.get(current_name)
            if current is not None and "menu" in str(current.get("type", "")):
                menu = current.setdefault("menu", {})
                menu[int(menu_item.group(1))] = menu_item.group(2).strip()

    return controls


def get_capabilities(camera: dict[str, Any]) -> dict[str, Any]:
    """Return static USB control capabilities for a discovered camera.

    On Linux, values come from v4l2-ctl. No stream is opened. Other platforms
    currently return an empty dictionary.
    """

    if not sys.platform.startswith("linux") or shutil.which("v4l2-ctl") is None:
        return {}
    device = camera.get("device")
    if not device:
        return {}

    result = _run(["v4l2-ctl", "-d", str(device), "--list-ctrls-menus"])
    if result is None or result.returncode != 0:
        result = _run(["v4l2-ctl", "-d", str(device), "--list-ctrls"])
    if result is None or result.returncode != 0:
        return {}

    controls = _parse_v4l2_controls(result.stdout)

    out: dict[str, Any] = {"controls": controls}
    gain = controls.get("gain")
    if gain:
        out["gain"] = gain.copy()
    ct = controls.get("white_balance_temperature")
    if ct:
        out["white_balance_ct"] = ct.copy()
    exp = controls.get("exposure_time_absolute")
    if exp:
        converted: dict[str, Any] = {}
        for key in ("min", "max", "step", "default", "value"):
            if key in exp:
                converted[key] = exp[key] * 0.1  # UVC unit = 100 microseconds
        converted["unit"] = "ms"
        out["exposure_ms"] = converted
    return out


def _parse_v4l2_modes(text: str) -> list[dict[str, Any]]:
    """Parse discrete V4L2 format/resolution/fps combinations.

    Continuous/stepwise size descriptions are preserved as descriptive entries
    rather than expanded into a huge synthetic list.
    """

    modes: list[dict[str, Any]] = []
    pixel_format: str | None = None
    description: str | None = None
    current: dict[str, Any] | None = None

    for raw in text.splitlines():
        fmt = _FORMAT_RE.match(raw)
        if fmt:
            pixel_format = fmt.group(2).strip()
            description = (fmt.group(3) or "").strip() or None
            current = None
            continue

        size = _SIZE_DISCRETE_RE.match(raw)
        if size and pixel_format:
            current = {
                "pixel_format": pixel_format,
                "description": description,
                "width": int(size.group(1)),
                "height": int(size.group(2)),
                "fps": [],
            }
            modes.append(current)
            continue

        other = _SIZE_OTHER_RE.match(raw)
        if other and pixel_format:
            current = {
                "pixel_format": pixel_format,
                "description": description,
                "size_type": other.group(1).lower(),
                "size_description": other.group(2).strip(),
                "fps": [],
            }
            modes.append(current)
            continue

        interval = _INTERVAL_FPS_RE.match(raw)
        if interval and current is not None:
            fps = float(interval.group(1))
            if fps not in current["fps"]:
                current["fps"].append(fps)

    return modes


def get_modes(camera: dict[str, Any]) -> list[dict[str, Any]]:
    """Return user-displayable USB capture modes without opening a stream."""

    if sys.platform == "win32":
        try:
            from camera_shared.backends.usb.camera_usb_windows import get_modes as get_windows_modes
        except ImportError:
            return []
        return get_windows_modes(camera)

    if not sys.platform.startswith("linux") or shutil.which("v4l2-ctl") is None:
        return []
    device = camera.get("device")
    if not device:
        return []
    result = _run(["v4l2-ctl", "-d", str(device), "--list-formats-ext"], timeout=5.0)
    if result is None or result.returncode != 0:
        return []
    return _parse_v4l2_modes(result.stdout)


def get_capture_target(camera: dict[str, Any]) -> dict[str, Any] | None:
    """Return a platform-specific capture target without opening a stream.

    Linux returns the V4L2 device path. Windows delegates DirectShow mapping to
    camera_usb_windows.py.
    """

    if sys.platform.startswith("linux"):
        device = camera.get("device")
        if not device:
            return None
        return {"backend": "v4l2", "device": str(device)}

    if sys.platform == "win32":
        try:
            from camera_shared.backends.usb.camera_usb_windows import get_capture_target as get_windows_capture_target
        except ImportError:
            return None
        return get_windows_capture_target(camera)

    return None


def get_controls(camera: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return raw static V4L2 controls for user-friendly listing."""

    capabilities = get_capabilities(camera)
    controls = capabilities.get("controls", {})
    return controls if isinstance(controls, dict) else {}

# ---------------------------------------------------------------------------
# Runtime helpers shared by USB capture tools
# ---------------------------------------------------------------------------


def largest_discrete_resolution(modes: list[dict[str, Any]]) -> tuple[int, int] | None:
    """Return the largest discrete capture resolution by pixel area."""

    sizes = {
        (int(mode["width"]), int(mode["height"]))
        for mode in modes
        if isinstance(mode.get("width"), int)
        and isinstance(mode.get("height"), int)
        and int(mode["width"]) > 0
        and int(mode["height"]) > 0
    }
    if not sizes:
        return None
    return max(sizes, key=lambda wh: (wh[0] * wh[1], wh[0], wh[1]))


def choose_capture_mode(
    modes: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    target_fps: float = 30.0,
    format_preference: tuple[str, ...] = ("YUYV", "MJPG"),
) -> dict[str, Any] | None:
    """Choose one discrete USB capture mode for a requested resolution.

    Selection policy used by roi-camera-usb.py:
      1. exact resolution match,
      2. FPS closest to target_fps,
      3. equal-distance tie -> lower FPS,
      4. equal FPS -> preferred pixel format (YUYV, then MJPG),
      5. deterministic lexical fallback for other formats.

    The returned dictionary is a copy of the source mode with one scalar
    ``selected_fps`` field added.
    """

    if width <= 0 or height <= 0 or target_fps <= 0:
        raise ValueError("width, height and target_fps must be positive")

    preference = {name.upper(): index for index, name in enumerate(format_preference)}
    candidates: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    for mode in modes:
        if mode.get("width") != width or mode.get("height") != height:
            continue
        pixel_format = str(mode.get("pixel_format") or "").upper()
        fps_values = mode.get("fps")
        if not isinstance(fps_values, list) or not fps_values:
            continue
        for raw_fps in fps_values:
            try:
                fps = float(raw_fps)
            except (TypeError, ValueError):
                continue
            if fps <= 0:
                continue
            score = (
                abs(fps - target_fps),
                fps,  # lower FPS wins an equal-distance tie
                preference.get(pixel_format, len(preference) + 1),
                pixel_format,
            )
            selected = dict(mode)
            selected["selected_fps"] = fps
            candidates.append((score, selected))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def find_menu_value(
    control: dict[str, Any] | None,
    *label_fragments: str,
    fallback: int | None = None,
) -> int | None:
    """Find a V4L2 menu value by case-insensitive label fragment."""

    if not control:
        return fallback
    menu = control.get("menu")
    if isinstance(menu, dict):
        wanted = tuple(fragment.casefold() for fragment in label_fragments if fragment)
        for raw_value, raw_label in menu.items():
            label = str(raw_label).casefold()
            if all(fragment in label for fragment in wanted):
                try:
                    return int(raw_value)
                except (TypeError, ValueError):
                    continue
    return fallback


def set_control(camera: dict[str, Any], name: str, value: int) -> bool:
    """Set one Linux V4L2 integer/menu control without opening a stream."""

    if not sys.platform.startswith("linux") or shutil.which("v4l2-ctl") is None:
        return False
    device = camera.get("device")
    if not device:
        return False
    result = _run(["v4l2-ctl", "-d", str(device), "-c", f"{name}={int(value)}"])
    return result is not None and result.returncode == 0


def get_control_value(camera: dict[str, Any], name: str) -> int | None:
    """Read one Linux V4L2 integer/menu control value."""

    if not sys.platform.startswith("linux") or shutil.which("v4l2-ctl") is None:
        return None
    device = camera.get("device")
    if not device:
        return None
    result = _run(["v4l2-ctl", "-d", str(device), "--get-ctrl", name])
    if result is None or result.returncode != 0:
        return None
    match = re.search(rf"^\s*{re.escape(name)}\s*:\s*(-?\d+)\s*$", result.stdout, re.M)
    if match is None:
        return None
    return int(match.group(1))


def quantize_control_value(control: dict[str, Any], requested: float) -> int:
    """Clamp and quantize a requested value to an integer V4L2 control."""

    minimum = int(control.get("min", round(requested)))
    maximum = int(control.get("max", round(requested)))
    step = max(1, int(control.get("step", 1)))
    raw = min(max(float(requested), minimum), maximum)
    quantized = minimum + round((raw - minimum) / step) * step
    return int(min(max(quantized, minimum), maximum))


def exposure_ms_to_absolute(control: dict[str, Any], exposure_ms: float) -> int:
    """Convert milliseconds to UVC exposure_time_absolute (100 us units)."""

    return quantize_control_value(control, float(exposure_ms) * 10.0)


def exposure_absolute_to_ms(value: int) -> float:
    """Convert UVC exposure_time_absolute (100 us units) to milliseconds."""

    return int(value) * 0.1


def set_control_verified(camera, name, value, report=None, attempts=3):
    """Bounded recovery for failed writes, including acceptance after timeout.

    Successful writes still need settled readback: some firmware normalizes
    numeric controls after streaming starts.
    """
    import time
    report = report or (lambda message: None)
    actual = None
    for attempt in range(attempts):
        if set_control(camera, name, value):
            return
        actual = get_control_value(camera, name)
        if actual == value:
            report(f'Control recovered by readback: {name}={value}')
            return
        report(f'Control write failed ({attempt+1}/{attempts}): {name}={value}; readback={actual}')
        if attempt+1 < attempts:
            time.sleep(.25 * (attempt+1))
    raise RuntimeError(f'Unable to set {name}={value} after {attempts} attempts; readback={actual}')
