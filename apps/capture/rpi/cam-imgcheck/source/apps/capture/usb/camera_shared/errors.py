"""Camera errors shared by all camera implementations and applications."""
class AcquisitionError(RuntimeError):
    """A fresh frame or camera response could not be obtained."""

class ControlRejected(ValueError):
    """Requested control is invalid or unsupported; current state is retained."""

class ControlFatal(RuntimeError):
    """A failed control transaction could not restore a known working state."""

class CameraDisconnected(AcquisitionError):
    """The previously selected physical device cannot be found."""
