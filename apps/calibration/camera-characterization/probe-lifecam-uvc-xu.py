#!/usr/bin/env python3

import ctypes
from ctypes import wintypes
import json
import struct
import sys
import uuid
from pathlib import Path


# ----------------------------------------------------------------------
# Target
# ----------------------------------------------------------------------

TARGET_VID = 0x045E
TARGET_PID = 0x0772

MAX_HCD = 32
MAX_PORTS_PER_HUB = 64

OUTPUT_JSON = Path("lifecam-uvc-xu.json")


# ----------------------------------------------------------------------
# Windows API
# ----------------------------------------------------------------------

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000

FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002

OPEN_EXISTING = 3

INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]

kernel32.CreateFileW.restype = wintypes.HANDLE


kernel32.DeviceIoControl.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    wintypes.LPVOID,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    wintypes.LPVOID,
]

kernel32.DeviceIoControl.restype = wintypes.BOOL


kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


# usbioctl.h:
#
# FILE_DEVICE_USB = 0x22
#
# HCD_GET_ROOT_HUB_NAME                 = 258
# USB_GET_NODE_INFORMATION              = 258
# USB_GET_DESCRIPTOR_FROM_NODE_CONNECTION = 260
# USB_GET_NODE_CONNECTION_NAME          = 261
#
# METHOD_BUFFERED = 0
# FILE_ANY_ACCESS = 0

def ctl_code(device_type, function, method=0, access=0):
    return (
        (device_type << 16)
        | (access << 14)
        | (function << 2)
        | method
    )


FILE_DEVICE_USB = 0x22

IOCTL_USB_GET_ROOT_HUB_NAME = ctl_code(
    FILE_DEVICE_USB, 258
)

IOCTL_USB_GET_DESCRIPTOR_FROM_NODE_CONNECTION = ctl_code(
    FILE_DEVICE_USB, 260
)

IOCTL_USB_GET_NODE_CONNECTION_NAME = ctl_code(
    FILE_DEVICE_USB, 261
)


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

def win_error(prefix):
    error = ctypes.get_last_error()
    return OSError(
        error,
        f"{prefix}: Windows error {error}",
    )


def open_device(path):
    handle = kernel32.CreateFileW(
        path,
        GENERIC_READ | GENERIC_WRITE,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )

    if handle == INVALID_HANDLE_VALUE:
        return None

    return handle


def close_device(handle):
    if handle not in (None, INVALID_HANDLE_VALUE):
        kernel32.CloseHandle(handle)


def ioctl_buffer(handle, code, buffer):
    returned = wintypes.DWORD(0)

    ok = kernel32.DeviceIoControl(
        handle,
        code,
        buffer,
        len(buffer),
        buffer,
        len(buffer),
        ctypes.byref(returned),
        None,
    )

    if not ok:
        return None

    return int(returned.value)


def decode_utf16z(data):
    if len(data) % 2:
        data = data[:-1]

    text = data.decode(
        "utf-16-le",
        errors="ignore",
    )

    return text.split("\x00", 1)[0]


def normalize_device_path(name):
    name = name.strip()

    if not name:
        return None

    if name.startswith("\\\\?\\"):
        return name

    if name.startswith("\\??\\"):
        return "\\\\?\\" + name[4:]

    if name.startswith("\\\\.\\"):
        return name

    return "\\\\.\\" + name


# ----------------------------------------------------------------------
# USB hub traversal
# ----------------------------------------------------------------------

def get_root_hub_name(hcd_handle):
    buf = ctypes.create_string_buffer(4096)

    returned = ioctl_buffer(
        hcd_handle,
        IOCTL_USB_GET_ROOT_HUB_NAME,
        buf,
    )

    if returned is None or returned < 6:
        return None

    actual_length = struct.unpack_from(
        "<I",
        buf.raw,
        0,
    )[0]

    if actual_length <= 4:
        return None

    end = min(
        actual_length,
        len(buf),
    )

    name = decode_utf16z(
        buf.raw[4:end]
    )

    return name or None


def get_child_hub_name(hub_handle, port):
    buf = ctypes.create_string_buffer(4096)

    struct.pack_into(
        "<I",
        buf,
        0,
        port,
    )

    returned = ioctl_buffer(
        hub_handle,
        IOCTL_USB_GET_NODE_CONNECTION_NAME,
        buf,
    )

    if returned is None or returned < 10:
        return None

    actual_length = struct.unpack_from(
        "<I",
        buf.raw,
        4,
    )[0]

    if actual_length <= 8:
        return None

    end = min(
        actual_length,
        len(buf),
    )

    name = decode_utf16z(
        buf.raw[8:end]
    )

    return name or None


# ----------------------------------------------------------------------
# Descriptor retrieval
# ----------------------------------------------------------------------

USB_REQUEST_GET_DESCRIPTOR = 0x06

USB_DEVICE_DESCRIPTOR_TYPE = 0x01
USB_CONFIGURATION_DESCRIPTOR_TYPE = 0x02


def get_descriptor(
    hub_handle,
    port,
    descriptor_type,
    descriptor_index,
    length,
    w_index=0,
):
    """
    USB_DESCRIPTOR_REQUEST:

        ULONG ConnectionIndex;

        setup:
            UCHAR  bmRequest;
            UCHAR  bRequest;
            USHORT wValue;
            USHORT wIndex;
            USHORT wLength;

        UCHAR Data[];
    """

    header_size = 12
    total_size = header_size + length

    buf = ctypes.create_string_buffer(
        total_size
    )

    w_value = (
        (descriptor_type << 8)
        | descriptor_index
    )

    struct.pack_into(
        "<IBBHHH",
        buf,
        0,

        port,

        0x80,  # device-to-host, standard, device
        USB_REQUEST_GET_DESCRIPTOR,

        w_value,
        w_index,
        length,
    )

    returned = ioctl_buffer(
        hub_handle,
        IOCTL_USB_GET_DESCRIPTOR_FROM_NODE_CONNECTION,
        buf,
    )

    if returned is None:
        return None

    available = max(
        0,
        min(
            length,
            returned - header_size,
        ),
    )

    if available <= 0:
        return None

    return bytes(
        buf.raw[
            header_size:
            header_size + available
        ]
    )


def get_device_descriptor(hub_handle, port):
    data = get_descriptor(
        hub_handle,
        port,
        USB_DEVICE_DESCRIPTOR_TYPE,
        0,
        18,
    )

    if data is None or len(data) < 18:
        return None

    if data[1] != USB_DEVICE_DESCRIPTOR_TYPE:
        return None

    return {
        "raw": data,
        "usb_version": struct.unpack_from(
            "<H", data, 2
        )[0],
        "device_class": data[4],
        "device_subclass": data[5],
        "device_protocol": data[6],
        "max_packet_size_0": data[7],
        "vid": struct.unpack_from(
            "<H", data, 8
        )[0],
        "pid": struct.unpack_from(
            "<H", data, 10
        )[0],
        "device_version": struct.unpack_from(
            "<H", data, 12
        )[0],
        "manufacturer_index": data[14],
        "product_index": data[15],
        "serial_index": data[16],
        "num_configurations": data[17],
    }


def get_configuration_descriptor(hub_handle, port):
    head = get_descriptor(
        hub_handle,
        port,
        USB_CONFIGURATION_DESCRIPTOR_TYPE,
        0,
        9,
    )

    if head is None or len(head) < 9:
        return None

    if head[1] != USB_CONFIGURATION_DESCRIPTOR_TYPE:
        return None

    total_length = struct.unpack_from(
        "<H",
        head,
        2,
    )[0]

    if total_length < 9 or total_length > 65535:
        return None

    full = get_descriptor(
        hub_handle,
        port,
        USB_CONFIGURATION_DESCRIPTOR_TYPE,
        0,
        total_length,
    )

    if full is None:
        return None

    return full


# ----------------------------------------------------------------------
# UVC descriptor parsing
# ----------------------------------------------------------------------

USB_DT_INTERFACE = 0x04

USB_DT_CS_INTERFACE = 0x24

USB_CLASS_VIDEO = 0x0E

UVC_SC_VIDEOCONTROL = 0x01

UVC_VC_HEADER = 0x01
UVC_VC_INPUT_TERMINAL = 0x02
UVC_VC_OUTPUT_TERMINAL = 0x03
UVC_VC_SELECTOR_UNIT = 0x04
UVC_VC_PROCESSING_UNIT = 0x05
UVC_VC_EXTENSION_UNIT = 0x06
UVC_VC_ENCODING_UNIT = 0x07


VC_SUBTYPE_NAMES = {
    UVC_VC_HEADER: "VC_HEADER",
    UVC_VC_INPUT_TERMINAL: "VC_INPUT_TERMINAL",
    UVC_VC_OUTPUT_TERMINAL: "VC_OUTPUT_TERMINAL",
    UVC_VC_SELECTOR_UNIT: "VC_SELECTOR_UNIT",
    UVC_VC_PROCESSING_UNIT: "VC_PROCESSING_UNIT",
    UVC_VC_EXTENSION_UNIT: "VC_EXTENSION_UNIT",
    UVC_VC_ENCODING_UNIT: "VC_ENCODING_UNIT",
}


def guid_from_uvc_bytes(raw):
    """
    Windows GUID byte ordering matches UUID(bytes_le=...):
    Data1/Data2/Data3 little-endian, Data4 byte order unchanged.
    """

    if len(raw) != 16:
        return None

    try:
        return str(
            uuid.UUID(bytes_le=raw)
        )
    except Exception:
        return None


def parse_extension_unit(desc):
    """
    UVC VC_EXTENSION_UNIT:

      0  bLength
      1  bDescriptorType = CS_INTERFACE
      2  bDescriptorSubtype = VC_EXTENSION_UNIT
      3  bUnitID
      4..19  guidExtensionCode
      20 bNumControls
      21 bNrInPins
      22... baSourceID[]
      ... bControlSize
      ... bmControls[]
      ... iExtension
    """

    if len(desc) < 24:
        return {
            "error": "descriptor too short",
            "raw_hex": desc.hex(" "),
        }

    unit_id = desc[3]

    guid_raw = desc[4:20]
    guid = guid_from_uvc_bytes(
        guid_raw
    )

    num_controls = desc[20]
    nr_in_pins = desc[21]

    pos = 22

    if pos + nr_in_pins > len(desc):
        return {
            "unit_id": unit_id,
            "guid": guid,
            "error": "truncated baSourceID",
            "raw_hex": desc.hex(" "),
        }

    source_ids = list(
        desc[pos:pos + nr_in_pins]
    )

    pos += nr_in_pins

    if pos >= len(desc):
        return {
            "unit_id": unit_id,
            "guid": guid,
            "source_ids": source_ids,
            "error": "missing bControlSize",
            "raw_hex": desc.hex(" "),
        }

    control_size = desc[pos]
    pos += 1

    if pos + control_size > len(desc):
        return {
            "unit_id": unit_id,
            "guid": guid,
            "source_ids": source_ids,
            "control_size": control_size,
            "error": "truncated bmControls",
            "raw_hex": desc.hex(" "),
        }

    controls = bytes(
        desc[pos:pos + control_size]
    )

    pos += control_size

    i_extension = (
        desc[pos]
        if pos < len(desc)
        else None
    )

    # Report selectors whose bits are set.
    selectors = []

    for byte_index, value in enumerate(controls):
        for bit in range(8):
            if value & (1 << bit):
                selectors.append(
                    byte_index * 8 + bit + 1
                )

    return {
        "unit_id": unit_id,
        "guid": guid,
        "guid_raw_hex": guid_raw.hex(" "),
        "num_controls": num_controls,
        "nr_in_pins": nr_in_pins,
        "source_ids": source_ids,
        "control_size": control_size,
        "controls_hex": controls.hex(" "),
        "enabled_control_selectors": selectors,
        "i_extension": i_extension,
        "raw_hex": desc.hex(" "),
    }


def parse_uvc_configuration(data):
    descriptors = []
    extension_units = []

    current_interface = None

    offset = 0

    while offset + 2 <= len(data):

        length = data[offset]
        dtype = data[offset + 1]

        if length < 2:
            break

        end = offset + length

        if end > len(data):
            break

        desc = data[offset:end]

        item = {
            "offset": offset,
            "length": length,
            "type": dtype,
            "raw_hex": desc.hex(" "),
        }

        if dtype == USB_DT_INTERFACE and length >= 9:

            current_interface = {
                "number": desc[2],
                "alternate_setting": desc[3],
                "num_endpoints": desc[4],
                "class": desc[5],
                "subclass": desc[6],
                "protocol": desc[7],
                "i_interface": desc[8],
            }

            item["interface"] = dict(
                current_interface
            )

        elif (
            dtype == USB_DT_CS_INTERFACE
            and length >= 3
            and current_interface is not None
            and current_interface["class"]
                == USB_CLASS_VIDEO
            and current_interface["subclass"]
                == UVC_SC_VIDEOCONTROL
        ):

            subtype = desc[2]

            item["vc_subtype"] = subtype
            item["vc_name"] = VC_SUBTYPE_NAMES.get(
                subtype,
                f"UNKNOWN_0x{subtype:02X}",
            )

            if subtype == UVC_VC_EXTENSION_UNIT:

                xu = parse_extension_unit(
                    desc
                )

                xu["offset"] = offset
                xu["interface_number"] = (
                    current_interface["number"]
                )

                extension_units.append(xu)

        descriptors.append(item)

        offset = end

    return {
        "descriptors": descriptors,
        "extension_units": extension_units,
    }


# ----------------------------------------------------------------------
# Search topology
# ----------------------------------------------------------------------

def scan_hub(
    hub_name,
    visited,
    matches,
    depth=0,
):
    if not hub_name:
        return

    key = hub_name.casefold()

    if key in visited:
        return

    visited.add(key)

    path = normalize_device_path(
        hub_name
    )

    handle = open_device(path)

    if handle is None:
        return

    try:
        for port in range(
            1,
            MAX_PORTS_PER_HUB + 1,
        ):

            device = get_device_descriptor(
                handle,
                port,
            )

            if device is not None:

                vid = device["vid"]
                pid = device["pid"]

                if (
                    vid == TARGET_VID
                    and pid == TARGET_PID
                ):

                    config = (
                        get_configuration_descriptor(
                            handle,
                            port,
                        )
                    )

                    match = {
                        "hub_name": hub_name,
                        "hub_path": path,
                        "port": port,
                        "vid": f"{vid:04x}",
                        "pid": f"{pid:04x}",
                        "usb_version_bcd":
                            f"0x{device['usb_version']:04x}",
                        "device_version_bcd":
                            f"0x{device['device_version']:04x}",
                        "device_class":
                            device["device_class"],
                        "device_subclass":
                            device["device_subclass"],
                        "device_protocol":
                            device["device_protocol"],
                        "num_configurations":
                            device["num_configurations"],
                    }

                    if config is not None:

                        parsed = (
                            parse_uvc_configuration(
                                config
                            )
                        )

                        match[
                            "configuration_length"
                        ] = len(config)

                        match[
                            "configuration_raw_hex"
                        ] = config.hex(" ")

                        match[
                            "extension_units"
                        ] = parsed[
                            "extension_units"
                        ]

                        match[
                            "descriptors"
                        ] = parsed[
                            "descriptors"
                        ]

                    matches.append(match)

            # If there is a hub attached to this port,
            # recurse into it.
            child_hub = get_child_hub_name(
                handle,
                port,
            )

            if child_hub:
                scan_hub(
                    child_hub,
                    visited,
                    matches,
                    depth + 1,
                )

    finally:
        close_device(handle)


def enumerate_root_hubs():
    roots = []

    for index in range(MAX_HCD):

        path = rf"\\.\HCD{index}"

        handle = open_device(path)

        if handle is None:
            continue

        try:
            root = get_root_hub_name(
                handle
            )

            if root:
                roots.append(
                    {
                        "hcd": index,
                        "name": root,
                    }
                )

        finally:
            close_device(handle)

    return roots


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------

def main():

    if sys.platform != "win32":
        raise RuntimeError(
            "This probe is Windows-only."
        )

    print(
        "Microsoft LifeCam Studio "
        "USB/UVC Extension Unit probe"
    )

    print("=" * 72)

    print(
        f"Target: VID={TARGET_VID:04X} "
        f"PID={TARGET_PID:04X}"
    )

    print(
        "Mode: READ ONLY "
        "(USB descriptor queries only)"
    )

    print()

    roots = enumerate_root_hubs()

    print(
        f"Root hubs found: {len(roots)}"
    )

    visited = set()
    matches = []

    for item in roots:

        print(
            f"Scanning HCD{item['hcd']}: "
            f"{item['name']}"
        )

        scan_hub(
            item["name"],
            visited,
            matches,
        )

    print()

    if not matches:

        print(
            "LifeCam Studio 045E:0772 "
            "was not found in USB topology."
        )

        raise SystemExit(1)

    print(
        f"LifeCam match(es): {len(matches)}"
    )

    for index, match in enumerate(
        matches,
        start=1,
    ):

        print()
        print("=" * 72)
        print(
            f"MATCH {index}: "
            f"{match['vid']}:{match['pid']}"
        )
        print("=" * 72)

        print(
            f"Hub:  {match['hub_name']}"
        )
        print(
            f"Port: {match['port']}"
        )

        print(
            "USB version: "
            f"{match['usb_version_bcd']}"
        )

        print(
            "Configuration length: "
            f"{match.get('configuration_length')}"
        )

        extension_units = (
            match.get(
                "extension_units",
                [],
            )
        )

        print(
            f"UVC Extension Units: "
            f"{len(extension_units)}"
        )

        for xu_index, xu in enumerate(
            extension_units,
            start=1,
        ):

            print()
            print(
                f"  Extension Unit {xu_index}"
            )
            print(
                f"    Unit ID:       "
                f"{xu.get('unit_id')}"
            )
            print(
                f"    Interface:     "
                f"{xu.get('interface_number')}"
            )
            print(
                f"    GUID:          "
                f"{xu.get('guid')}"
            )
            print(
                f"    GUID raw:      "
                f"{xu.get('guid_raw_hex')}"
            )
            print(
                f"    bNumControls:  "
                f"{xu.get('num_controls')}"
            )
            print(
                f"    bControlSize:  "
                f"{xu.get('control_size')}"
            )
            print(
                f"    bmControls:    "
                f"{xu.get('controls_hex')}"
            )
            print(
                "    Enabled selectors: "
                + str(
                    xu.get(
                        "enabled_control_selectors"
                    )
                )
            )
            print(
                f"    Source IDs:    "
                f"{xu.get('source_ids')}"
            )
            print(
                f"    iExtension:    "
                f"{xu.get('i_extension')}"
            )

            if xu.get("error"):
                print(
                    f"    Parse warning: "
                    f"{xu['error']}"
                )

    payload = {
        "target_vid": f"{TARGET_VID:04x}",
        "target_pid": f"{TARGET_PID:04x}",
        "root_hubs": roots,
        "matches": matches,
    }

    OUTPUT_JSON.write_text(
        json.dumps(
            payload,
            indent=2,
        ),
        encoding="utf-8",
    )

    print()
    print(
        f"Full descriptor dump saved to: "
        f"{OUTPUT_JSON}"
    )


if __name__ == "__main__":
    main()