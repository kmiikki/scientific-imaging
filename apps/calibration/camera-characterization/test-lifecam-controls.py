from pprint import pprint

from camera_shared.backends.usb.camera_usb_windows import (
    get_control_capabilities,
    get_native_exposure,
)

camera = {
    "key": "045e:0772",
    "name": "Microsoft LifeCam Studio",
    "usb_interface": "00",
}

caps = get_control_capabilities(camera)

print("Microsoft LifeCam Studio DirectShow controls")
print("=" * 50)

for name, value in caps.items():
    if name not in ("device_name", "device_path"):
        print()
        print(name)
        pprint(value)

print()
print("Native exposure:")
pprint(get_native_exposure(caps))