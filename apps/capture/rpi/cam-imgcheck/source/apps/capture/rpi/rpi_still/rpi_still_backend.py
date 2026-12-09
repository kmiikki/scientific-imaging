"""Still main stream plus smaller RGB preview, using the approved ROI verifier.

Only the stream configuration/array selection is adapted. Control readback,
request freshness, timeout cleanup and AF recovery remain the ROI implementation.
"""
from copy import deepcopy
from datetime import datetime
import json
import math
import time

import numpy as np

if __package__:
    from .rpi_still_deps import roi_camera as rc
else:
    from rpi_still_deps import roi_camera as rc


class _Request:
    def __init__(self, request, stream, companion=None):
        self.companion = companion
        self.request, self.stream = request, stream

    def get_metadata(self):
        return self.request.get_metadata()

    def make_array(self, name):
        if self.companion is not None and self.stream == name == 'main':
            self.companion(self.request.make_array('lores').copy())
        return self.request.make_array(self.stream if name == 'main' else name)

    def release(self):
        self.request.release()


class _StillCamera:
    def __init__(self, picam, preview_width):
        self.real = picam
        self.preview_width = preview_width
        self.stream = 'lores'
        self.companion = None

    def __getattr__(self, name):
        return getattr(self.real, name)

    def create_preview_configuration(self, **kwargs):
        width, height = kwargs['main']['size']
        scale = min(1.0, self.preview_width / width)
        size = (max(2, int(width * scale) // 2 * 2), max(2, int(height * scale) // 2 * 2))
        # Pi 5 supports RGB lores. Same channel order/color space as main avoids
        # a second YUV range/matrix interpretation. preserve_ar=False shares
        # main's FOV even when even-pixel alignment slightly changes the ratio.
        kwargs['lores'] = {'format': 'RGB888', 'size': size, 'preserve_ar': False}
        kwargs['display'] = None
        return self.real.create_still_configuration(**kwargs)

    def wait(self, job, **kwargs):
        result = self.real.wait(job, **kwargs)
        return _Request(result, self.stream, self.companion) if hasattr(result, 'make_array') else result


class StillCapture(rc.PicameraCapture):
    def __init__(self, camera, *, factory=None, preview_width=960, fps=None):
        self.target_fps = fps
        self.full_resolution = None
        super().__init__(camera, factory=lambda index: _StillCamera(
            (factory or rc._picamera_factory)(index), preview_width))

    def configure(self, mode, resolution, settings, **kwargs):
        w, h = resolution
        if min(w, h) < 2 or w > mode['size'][0] or h > mode['size'][1]:
            raise ValueError('capture resolution must fit the selected sensor mode; upscaling is not allowed')
        result = super().configure(mode, resolution, settings, **kwargs)
        actual = self.picam.camera_configuration()
        preview = actual['lores']
        if preview['format'] != 'RGB888' or preview.get('preserve_ar', False):
            raise ValueError('Pi 5 RGB888 lores with the same FOV as main is required')
        self.full_resolution = tuple(resolution)
        self.preview_resolution = tuple(preview['size'])
        # libcamera Transform/PixelFormat objects in camera_configuration() are
        # not necessarily pickleable; retain their printable diagnostic form.
        self.sensor_mode = json.loads(json.dumps(rc._diagnostic_json(mode), default=str))
        self.actual_configuration = json.loads(json.dumps(rc._diagnostic_json(actual), default=str))
        return result

    def set_exposure(self, milliseconds):
        # Reuse dynamic ExposureTime/AnalogueGain validation and reset semantics.
        result = super().set_exposure(milliseconds)
        if self.target_fps is not None:
            low, high = self.frame_limits
            duration = round(1_000_000 / self.target_fps)
            if not low <= duration <= high:
                raise ValueError(f'fps requires frame duration {duration} us outside [{low}, {high}]')
            self.picam.set_controls({'FrameDurationLimits': (duration, int(high))})
        return result

    def read(self, *, record_preview=True):
        original = self.resolution
        if self.full_resolution is not None:
            self.resolution = self.preview_resolution if self.picam.stream == 'lores' else self.full_resolution
        try:
            return super().read(record_preview=record_preview)
        finally:
            self.resolution = original

    def read_lores(self):
        """Own one RGB lores frame without changing the verifier's state."""
        if self.closed or not self.started:
            raise rc.ROICameraError('read requested from a stopped camera')
        picam = self.picam.real
        job = picam.capture_request(wait=False, flush=False)
        try:
            request = picam.wait(job, timeout=self.timeout)
        except TimeoutError:
            picam.cancel_all_and_flush()
            raise
        try:
            image = request.make_array('lores').copy()
            metadata = dict(request.get_metadata())
        finally:
            request.release()
        width, height = self.preview_resolution
        if image.shape != (height, width, 3) or image.dtype != np.uint8:
            raise rc.ROICameraError('unexpected RGB lores frame shape or dtype')
        return image, metadata

    def capture_still(self, *, timed=False, companion=None):
        self.picam.companion = companion
        self.picam.stream = 'main'
        # No queued pre-button frame. The verifier checks the exposure start,
        # not merely delivery time. Keep control-settling checks if still pending.
        self.flush = time.monotonic_ns()
        self.pending = True
        try:
            self.measure_still = timed
            _, image = self.read(record_preview=False)
            received_at = datetime.now().astimezone().isoformat(timespec='milliseconds')
            record = self._snapshot()
            if timed:
                received_at = self.frame_received_at
                record['timing_ns'] = self.still_timing.copy()
            record['tool'] = 'camera.py'
            record['requested_controls'] = deepcopy(self.requested_controls())
            record['stream_configuration'] = rc._diagnostic_json(self.actual_configuration)
            record['sensor_mode'] = rc._diagnostic_json(self.sensor_mode)
            return image, record, received_at
        finally:
            self.picam.companion = None
            self.measure_still = False
            self.picam.stream = 'lores'

    def step_exposure(self, direction, *, ev=1/3, observed_us=None, verify=True):
        old = self.manual_us if self.manual_us is not None else self.metadata.get('ExposureTime')
        if observed_us is not None:
            old = observed_us
        if not rc._finite(old) or old <= 0:
            raise ValueError('no current exposure readback available')
        low, high = self.exposure_limits
        value = round(old * 2 ** (direction * ev))
        if value == round(old):
            value += direction
        value = min(math.floor(high), max(math.ceil(low), value))
        self.set_exposure(value / 1000)
        if verify:
            self.read(record_preview=False)
        return value / 1000
