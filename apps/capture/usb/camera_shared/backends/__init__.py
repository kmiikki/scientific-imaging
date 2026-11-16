"""Backend loading is lazy: importing shared helpers never loads a USB driver."""
def get_backend(name="usb"):
    if name == "usb":
        from .usb.backend import USBBackend
        return USBBackend()
    raise ValueError(f"Camera backend {name!r} is not implemented")
