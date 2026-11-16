"""USB stream acquisition and verified V4L2 controls shared by capture tools.

The worker drains the stream even when terminal input or disk I/O is pending.
Control integers are native V4L2 units. Capability-guarded exposure mappings
are supplied by the USB control adapter, independently of stream policy.
"""
from __future__ import annotations
from datetime import datetime
import threading
import time
import math
import cv2
from camera_shared.backends.usb import camera_usb as usb

EXPOSURE_STEPS = (1000, 500, 250, 125, 100, 80, 60, 50, 40, 33.3, 25, 20, 15, 10, 5, 2.5, 1, .75, .5, .25, .1)


def control_names(controls):
    def first(*names):
        return next((n for n in names if n in controls), None)
    return {
        'ae': first('auto_exposure', 'exposure_auto'),
        'exposure': first('exposure_time_absolute', 'exposure_absolute'),
        'awb': first('white_balance_automatic', 'white_balance_temperature_auto'),
        'ct': first('white_balance_temperature'),
        'r': first('red_balance'), 'b': first('blue_balance'),
        'gain': first('gain'),
    }


def validate_control(controls, name, value):
    if not name or name not in controls:
        raise ValueError('Requested camera control is not supported')
    info = controls[name]
    if not math.isfinite(float(value)) or int(value) != value:
        raise ValueError(f'{name} requires a native integer value')
    value = int(value)
    if 'min' in info and value < info['min'] or 'max' in info and value > info['max']:
        raise ValueError(f'{name}={value} is outside {info.get("min")}..{info.get("max")}')
    if (value - info.get('min', 0)) % max(1, info.get('step', 1)):
        raise ValueError(f'{name}={value} does not match step {info["step"]}')
    if info.get('menu') and value not in info['menu'] and str(value) not in info['menu']:
        raise ValueError(f'{name}: unsupported menu value {value}')
    return value


def requested_controls(settings, controls, *, exposure_mapping=None):
    n = control_names(controls)
    pairs = []
    exp = settings.get('exposure', {})
    if 'auto' in exp:
        if n['ae']:
            value = usb.find_menu_value(controls[n['ae']], 'manual' if not exp['auto'] else 'aperture', fallback=None)
            if value is None and exp['auto']:
                value = usb.find_menu_value(controls[n['ae']], 'auto', fallback=None)
            if value is None:
                raise ValueError('Camera has no suitable auto/manual exposure mode')
            pairs.append((n['ae'], value))
        elif exp['auto']:
            raise ValueError('Camera does not expose automatic exposure control')
    if exp.get('auto') is False:
        if exposure_mapping is not None and exposure_mapping.active:
            raw = exposure_mapping.map_ms(exp['exposure_ms'])
        else:
            raw = exp['exposure_ms'] * 10
            if not math.isclose(raw, round(raw), abs_tol=1e-8):
                raise ValueError('Exposure must be representable in native 0.1 ms units')
            raw = round(raw)
        pairs.append((n['exposure'], raw))
    if 'gain' in exp:
        pairs.append((n['gain'], exp['gain']))
    wb = settings.get('white_balance', {})
    if 'auto' in wb:
        if n['awb']:
            pairs.append((n['awb'], int(wb['auto'])))
        elif wb['auto']:
            raise ValueError('Camera does not expose automatic white balance')
    if wb.get('auto') is False:
        method = wb.get('manual_mode', 'ct' if 'ct_k' in wb else 'gains')
        if method == 'ct':
            pairs.append((n['ct'], wb['ct_k']))
        else:
            pairs.extend(((n['r'], wb['rgain']), (n['b'], wb['bgain'])))
    return [(name, validate_control(controls, name, value)) for name, value in pairs]


def apply_settings(camera, settings, report=None):
    from .exposure_quirks import select_exposure_mapping
    controls = usb.get_controls(camera)
    pairs = requested_controls(settings, controls,
                               exposure_mapping=select_exposure_mapping(camera, controls))
    for name, value in pairs:
        usb.set_control_verified(camera, name, value, report)
        if name == control_names(controls)['ae'] and settings.get('exposure', {}).get('auto') is False:
            dynamic = controls.get('exposure_dynamic_framerate')
            if dynamic is not None and 'inactive' not in dynamic.get('flags', []):
                usb.set_control_verified(camera, 'exposure_dynamic_framerate', 1, report)
    return dict(pairs)


def read_controls(camera):
    controls = usb.get_controls(camera)
    return {k: v.get('value') for k, v in controls.items()}


def select_mode(modes, settings):
    resolution = settings['resolution']
    stream = settings['stream']
    candidates = [m for m in modes if m.get('width') == resolution['width'] and m.get('height') == resolution['height'] and m.get('pixel_format') == stream['fourcc']]
    fps = stream['fps']
    if not any(any(abs(float(f)-fps) < .01 for f in m.get('fps', [])) for m in candidates):
        raise ValueError('Requested resolution/format/FPS is not a supported V4L2 mode')
    return resolution['width'], resolution['height'], stream['fourcc'], fps


class FrameStream:
    def __init__(self, camera, mode):
        self.camera, self.mode = camera, mode
        self.lock = threading.Condition()
        self.latest = None
        self.sequence = 0
        self.error = None
        observed = read_controls(camera)
        old_exposure_s = max(float(observed.get(n) or 0)/10000
                             for n in ('exposure_time_absolute', 'exposure_absolute'))
        self.frame_timeout = max(3.0, old_exposure_s*2 + 2)
        self.stop_event = threading.Event()
        self.cap = cv2.VideoCapture(camera['device'], cv2.CAP_V4L2)
        if not self.cap.isOpened():
            self.cap.release()
            raise RuntimeError('Unable to open selected capture camera')
        w, h, fourcc, fps = mode
        self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*fourcc))
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
        self.cap.set(cv2.CAP_PROP_FPS, fps)
        self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        actual_fourcc = int(self.cap.get(cv2.CAP_PROP_FOURCC))
        actual = ''.join(chr((actual_fourcc >> (i*8)) & 255) for i in range(4))
        self.actual = {'width': int(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)), 'height': int(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)), 'fourcc': actual, 'fps': self.cap.get(cv2.CAP_PROP_FPS)}
        if (self.actual['width'], self.actual['height'], actual) != (w, h, fourcc) or not math.isclose(self.actual['fps'], fps, rel_tol=.01):
            self.cap.release()
            raise RuntimeError('Camera/OpenCV did not accept requested capture mode')
        self.thread = threading.Thread(target=self._run, name='usb-capture', daemon=True)
        self.thread.start()

    def _run(self):
        try:
            while not self.stop_event.is_set():
                ok, frame = self.cap.read()
                mono, wall = time.monotonic(), datetime.now().astimezone()
                if not ok or frame is None or frame.shape[:2] != (self.mode[1], self.mode[0]):
                    raise RuntimeError('Camera frame read failed or dimensions changed')
                with self.lock:
                    self.sequence += 1
                    self.latest = (self.sequence, mono, wall, frame)
                    self.lock.notify_all()
        except Exception as exc:
            with self.lock:
                self.error = exc
                self.lock.notify_all()
        finally:
            self.cap.release()

    def get(self, after=0, timeout=None):
        timeout = self.frame_timeout if timeout is None else timeout
        deadline = time.monotonic() + timeout
        with self.lock:
            while self.latest is None or self.latest[0] <= after:
                if self.error:
                    raise self.error
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError('Timed out waiting for a fresh camera frame')
                self.lock.wait(min(remaining, .1))
            if self.error:
                raise self.error
            return self.latest

    def close(self):
        self.stop_event.set()
        self.thread.join(timeout=self.frame_timeout)
        if self.thread.is_alive():
            raise RuntimeError('Capture thread did not stop; camera stream may be blocked')
        # Only the acquisition thread releases the stream (avoids double-free).


def settle(stream, expected, show=None, minimum=.5, frames=4, timeout=8):
    # Cover requested and previous (possibly auto) exposure while draining.
    observed = read_controls(stream.camera)
    exposure_s = max([0.0] + [float(values.get(name) or 0)/10000
        for values in (expected, observed)
        for name in ('exposure_time_absolute', 'exposure_absolute')])
    stream.frame_timeout = max(3.0, exposure_s*2 + 2)
    minimum = max(minimum, exposure_s*2)
    timeout = max(timeout, minimum + (frames+2)*max(exposure_s, 1/stream.mode[3]) + 3)
    start = time.monotonic()
    initial = stream.sequence
    stable = 0
    previous = None
    last_poll = 0
    while time.monotonic() - start < timeout:
        packet = stream.get(timeout=stream.frame_timeout)
        if show:
            show(packet[3])
        now = time.monotonic()
        if now-start < minimum or packet[0]-initial < frames:
            time.sleep(.01)
            continue
        if now-last_poll < .15:
            time.sleep(.01)
            continue
        readback = read_controls(stream.camera)
        signature = tuple(readback.get(n) for n in expected)
        # Mode selectors must equal requested mode. Numeric firmware rounding
        # is reported, accepted only after stable reads, and persisted separately.
        names = control_names(usb.get_controls(stream.camera))
        for n in (names['ae'], names['awb']):
            if n in expected and readback.get(n) != expected[n]:
                raise RuntimeError(f'{n} readback does not match requested mode')
        if all(v is not None for v in signature):
            stable = stable + 1 if signature == previous else 1
        else:
            stable = 0
        previous, last_poll = signature, now
        if stable >= 2:
            expname = names['exposure']
            if expname in expected and readback.get(expname) != expected[expname]:
                raise RuntimeError(f'Manual exposure readback mismatch: requested {expected[expname]/10:g} ms, actual {readback.get(expname)/10:g} ms')
            return readback
    raise RuntimeError('Camera controls did not settle before timeout')
