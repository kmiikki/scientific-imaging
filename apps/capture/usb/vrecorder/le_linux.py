"""LE V4L2 source/control boundary. No stream owner, native helper or scheduler."""
from copy import deepcopy
import os
import re
import shutil

from camera_shared.backends.usb import camera_usb as usb
from camera_shared.backends.usb.controls import CameraControls
from camera_shared.backends.usb.camera_capture_usb import control_names
from .config import select_camera, prepare_controls

INPUT_FORMATS = {'MJPG': 'mjpeg', 'H264': 'h264', 'YUYV': 'yuyv422',
                 'UYVY': 'uyvy422', 'NV12': 'nv12'}


def discover(selector, *, interactive=False):
    if not shutil.which('v4l2-ctl') or not shutil.which('udevadm'):
        raise ValueError('Linux LE needs v4l2-ctl (v4l-utils) and udevadm for USB discovery')
    if selector.get('instance_id'):
        raise ValueError('Windows instance_id cannot select a Linux V4L2 camera')
    if selector.get('device') and selector.get('by_id') and os.path.realpath(selector['device']) != os.path.realpath(selector['by_id']):
        raise ValueError('Conflicting device and by_id selectors')
    camera = select_camera(usb.discover_cameras(), device=selector.get('by_id') or selector.get('device'),
                           key=selector.get('key'), serial=selector.get('serial'), interactive=interactive)
    # Shared discovery filters metadata nodes and deduplicates physical cameras.
    modes = [m for m in usb.get_modes(camera) if 'width' in m and 'height' in m
             and m.get('pixel_format') in INPUT_FORMATS and m.get('fps')]
    if not modes:
        raise ValueError('Selected camera is unavailable or advertises no supported discrete V4L2 modes')
    return {**camera, 'backend': 'v4l2'}, modes


def verify_device(camera):
    """A per-recording reopen must not silently bind a recycled /dev/videoN."""
    for current in usb.discover_cameras():
        if os.path.realpath(current['device']) != os.path.realpath(camera['device']):
            continue
        fields = ['key'] + [k for k in ('serial', 'path') if camera.get(k)]
        if all(current.get(k) == camera.get(k) for k in fields):
            return
    raise OSError('Selected V4L2 camera disconnected, changed identity or is inaccessible; reselect it')


def v4l2_input(device, mode):
    if not isinstance(device, str) or not device.startswith('/dev/') or any(c in device for c in '\r\n\x00'):
        raise ValueError('An explicitly discovered /dev/ V4L2 capture path is required')
    return ['-f', 'v4l2', '-input_format', INPUT_FORMATS[mode.pixel_format],
            '-video_size', f'{mode.width}x{mode.height}', '-framerate', str(mode.fps), '-i', device]


def parse_input(line):
    """Only called within Input #0; codec FourCC hex is never geometry."""
    match = re.search(r'Video:\s*(\w+).*?\s(\d+)x(\d+)(?:\s*(?:,|\[|$))'
                      r'.*?\b(\d+(?:\.\d+)?(?:/\d+)?)\s+fps\b', line)
    if not match:
        return None
    return {'codec': match[1], 'width': int(match[2]), 'height': int(match[3]),
            'fps': match[4], 'evidence': line[:2000],
            'verification_scope': 'FFmpeg negotiated V4L2 input diagnostic; not sensor cadence'}


class LinuxControls:
    """Prepare without writes; reapply before each owner, verify after STREAMON.

    Uses only the shared UVC absolute-control mapping, including capability-guarded
    LifeCam behavior. Unknown/private exposure controls are never unit-guessed.
    """
    def __init__(self, camera, settings, mode):
        self.camera = camera
        self.mode = mode
        self.settings = deepcopy(settings)
        self.adapter = CameraControls(camera, None, True, fixed_fps=True)
        caps = usb.get_controls(camera)
        names = control_names(caps)
        self.warnings = []
        for field, name in (('exposure', 'ae'), ('white_balance', 'awb')):
            if self.settings.get(field, {}).get('auto') is True and not names[name]:
                self.settings[field].pop('auto')
                self.warnings.append(f'{field}: automatic control unavailable; actual state unknown')
        self.pairs = prepare_controls(self.adapter, self.settings, float(mode.fps))
        self.metadata = {'requested': deepcopy(settings), 'verification': 'not-applied',
                         'actual': None, 'warnings': self.warnings,
                         'semantics': 'V4L2 control settings, not measured sensor integration time',
                         **self.adapter.diagnostics()}

    def apply(self):
        self.metadata.pop('native_stream_readback', None)
        self.metadata.pop('error', None)
        try:
            pairs = prepare_controls(self.adapter, self.settings, float(self.mode.fps))
            if pairs != self.pairs:
                raise ValueError('Control capabilities changed since validation; reselect the camera')
            actual = self.adapter.apply(self.settings)
        except Exception as exc:
            self.metadata.update(verification='application-or-readback-failed', error=str(exc))
            raise
        self.metadata.update(verification='pre-open-readback', actual=actual,
                             native_requested=dict(self.pairs), **self.adapter.diagnostics())
        self.metadata['warnings'] = self.warnings + self.adapter.notices()

    def verify(self):
        observed = usb.get_controls(self.camera)
        actual = {name: observed.get(name, {}).get('value') for name, _ in self.pairs}
        self.metadata['native_stream_readback'] = actual
        if any(actual[name] != value for name, value in self.pairs):
            self.metadata['verification'] = 'stream-readback-failed'
            raise ValueError('V4L2 controls changed or readback unavailable after source open')
        self.metadata['verification'] = 'stream-readback' if self.pairs else 'no-controls-requested'
