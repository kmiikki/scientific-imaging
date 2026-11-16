# Raspberry Pi camera extension point

No CSI/Picamera2 backend is implemented in this release. A future backend must
implement camera_shared.interfaces.CameraBackend and Camera, including verified
control transactions, fresh frames, monotonic receive times, unique frame IDs
across reopens and bounded shutdown. Register it in get_backend only when working.
USB cameras connected to a Raspberry Pi continue to use the USB backend.

The shared preview, ROI, settle and detection modules import no USB code.
Video encoding is a separate future capability: do not route native RPi video
through OpenCV solely to satisfy the still-frame Camera protocol. Design that
capability alongside vrecorder, with explicit support/range discovery.
