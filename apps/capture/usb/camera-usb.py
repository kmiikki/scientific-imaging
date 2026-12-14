#!/usr/bin/env python3
"""Interactive USB still capture. Linux/V4L2 or Windows/DirectShow; complete camera.json (legacy usbcam.json) skips camera prompts.

Space/Enter capture; Esc/Q exit; V ROI/FOV; R rotate; T text; F fullscreen;
G grayscale; I inverse; +/- exposure; . 20 ms; 0 auto exposure.
"""
from __future__ import annotations
import argparse
from copy import deepcopy
from datetime import datetime
import json
import math
import os
from pathlib import Path
import queue
import sys
import threading
import time
import traceback
# Disable the optional accessibility bridge before HighGUI initializes GTK.
# Respect an explicit NO_AT_BRIDGE=0 for users of assistive technology.
os.environ.setdefault('NO_AT_BRIDGE', '1')
import cv2
from camera_shared.backends.usb import camera_usb as usb
from camera_shared.camera_common import (create_config, deep_merge, settings_payload, load_config,
    resolve_config_tree, validate_config, validate_filename_part, committed_config)
from camera_shared.still_defaults import CAPTURE_DEFAULTS, TRANSFORM_DEFAULTS, get_camera_defaults
from camera_shared.roi_common import load_roi, resolve_roi, find_roi_file
from camera_shared.camera_preview import PreviewWindow, crop_image, transform_image
from camera_shared.terminal_output import add_output_arguments, resolve_output_level
from camera_shared.backends.usb.camera_capture_usb import (FrameStream, apply_settings, read_controls, settle,
    select_mode, control_names, validate_control, requested_controls, EXPOSURE_STEPS)
from camera_shared.camera_session import (Reporter, image_name, existing_numbers, create_session_paths,
    encode_image, save_capture)

from camera_shared.dataset_metadata import portable_config_sources, portable_roi
from camera_shared.image_metadata import capture_metadata, resolve_attribution

VERSION = '0.3.8'
MISSING = object()


# Preserve the Linux/V4L2 implementation imported from camera_capture_usb.py.
_LinuxFrameStream = FrameStream
_linux_apply_settings = apply_settings
_linux_read_controls = read_controls
_linux_settle = settle


def _windows_helper():
    from camera_shared.backends.usb import camera_usb_windows as helper
    api = getattr(helper, 'WINDOWS_HELPER_API', 0)
    if api < 7:
        raise RuntimeError(
            'camera_usb_windows.py is too old; API 7 or newer is required'
        )
    return helper


def _windows_capabilities(camera):
    cached = camera.get('_windows_capabilities')
    if isinstance(cached, dict):
        return cached
    helper = _windows_helper()
    capabilities = helper.get_control_capabilities(camera)
    camera['_windows_capabilities'] = capabilities
    return capabilities


def _windows_controls(camera):
    """Translate DirectShow capabilities to the common control-name model.

    These dictionaries are used only for prompting/validation. Runtime writes
    still go through camera_usb_windows.py so DirectShow auto/manual flags are
    handled correctly.
    """
    helper = _windows_helper()
    capabilities = _windows_capabilities(camera)
    controls = {}

    exposure = capabilities.get('exposure')
    if isinstance(exposure, dict):
        raw_min = int(exposure.get('min', -13))
        raw_max = int(exposure.get('max', 0))
        raw_default = int(exposure.get('default_value', exposure.get('default', raw_min)))
        ms_min = helper.exposure_raw_to_ms(raw_min)
        ms_max = helper.exposure_raw_to_ms(raw_max)
        ms_default = helper.exposure_raw_to_ms(raw_default)
        controls['exposure_time_absolute'] = {
            'type': 'integer',
            'min': int(round(ms_min * 10.0)),
            'max': int(round(ms_max * 10.0)),
            'step': 1,
            'default': int(round(ms_default * 10.0)),
            'value': int(round(helper.exposure_raw_to_ms(int(exposure.get('current', raw_default))) * 10.0)),
            'directshow_raw_min': raw_min,
            'directshow_raw_max': raw_max,
        }
        caps = int(exposure.get('caps', 0))
        if caps & 0x2:
            controls['auto_exposure'] = {
                'type': 'menu',
                'min': 0,
                'max': 1,
                'step': 1,
                'default': 1,
                'value': 1 if int(exposure.get('current_flags', 0)) & 0x2 else 0,
                'menu': {0: 'Manual Mode', 1: 'Auto Mode'},
            }

    gain = capabilities.get('gain')
    # Only advertise fixed gain if DirectShow explicitly supports Manual.
    if isinstance(gain, dict) and (int(gain.get('caps', 0)) & 0x1):
        controls['gain'] = {
            'type': 'integer',
            'min': int(gain['min']),
            'max': int(gain['max']),
            'step': int(gain.get('step', 1) or 1),
            'default': int(gain.get('default_value', gain.get('default', gain['min']))),
            'value': int(gain.get('current', gain.get('default_value', gain['min']))),
        }

    wb = capabilities.get('white_balance_temperature')
    if isinstance(wb, dict):
        controls['white_balance_temperature'] = {
            'type': 'integer',
            'min': int(wb['min']),
            'max': int(wb['max']),
            'step': int(wb.get('step', 1) or 1),
            'default': int(wb.get('default_value', wb.get('default', wb['min']))),
            'value': int(wb.get('current', wb.get('default_value', wb['min']))),
        }
        caps = int(wb.get('caps', 0))
        if caps & 0x2:
            controls['white_balance_automatic'] = {
                'type': 'boolean',
                'min': 0,
                'max': 1,
                'step': 1,
                'default': 1,
                'value': 1 if int(wb.get('current_flags', 0)) & 0x2 else 0,
            }

    return controls


def _windows_validate_exposure(camera, value_ms):
    if not isinstance(value_ms, (int, float)) or not math.isfinite(value_ms) or value_ms <= 0:
        raise ValueError('Exposure must be positive and finite')
    helper = _windows_helper()
    capabilities = _windows_capabilities(camera)
    info = capabilities.get('exposure')
    if not isinstance(info, dict):
        raise ValueError('Camera has no supported manual exposure control')
    raw = helper.exposure_ms_to_raw(float(value_ms))
    raw_min = int(info.get('min', raw))
    raw_max = int(info.get('max', raw))
    if raw < raw_min or raw > raw_max:
        min_ms = helper.exposure_raw_to_ms(raw_min)
        max_ms = helper.exposure_raw_to_ms(raw_max)
        raise ValueError(
            f'Exposure quantizes outside the DirectShow range '
            f'{min_ms:g}..{max_ms:g} ms'
        )


def _canonical_fourcc(text):
    value = str(text or '').upper()
    return 'YUYV' if value == 'YUY2' else value


class _WindowsFrameStream:
    """Latest-frame DirectShow stream with the same interface used by camera-usb."""

    def __init__(self, camera, mode):
        target = usb.get_capture_target(camera)
        if not target or target.get('backend') != 'dshow':
            raise RuntimeError('Selected camera has no usable DirectShow capture mapping')
        index = target.get('index')
        if index is None:
            raise RuntimeError('DirectShow capture index is unavailable')

        width, height, fourcc, fps = mode
        self.camera = camera
        self.capabilities = _windows_capabilities(camera)
        self.cap_lock = threading.RLock()

        # DirectShow camera open can fail transiently on Windows, especially
        # after device enumeration/control probing. Retry a few times before
        # declaring the mapping unusable.
        self.cap = None
        open_errors = []
        for attempt in range(1, 5):
            cap = cv2.VideoCapture(int(index), cv2.CAP_DSHOW)
            if cap.isOpened():
                self.cap = cap
                break
            cap.release()
            open_errors.append(f'attempt {attempt}')
            time.sleep(0.25 * attempt)

        if self.cap is None:
            raise RuntimeError(
                f'Unable to open DirectShow {index}: '
                f'{target.get("name") or camera.get("name")} '
                f'after {len(open_errors)} attempts'
            )

        if fourcc:
            self.cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*str(fourcc)[:4]))
        self.cap.set(cv2.CAP_PROP_FRAME_WIDTH, int(width))
        self.cap.set(cv2.CAP_PROP_FRAME_HEIGHT, int(height))
        self.cap.set(cv2.CAP_PROP_FPS, float(fps))
        if hasattr(cv2, 'CAP_PROP_BUFFERSIZE'):
            self.cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)

        actual_width = int(round(self.cap.get(cv2.CAP_PROP_FRAME_WIDTH)))
        actual_height = int(round(self.cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))
        actual_fps = float(self.cap.get(cv2.CAP_PROP_FPS))
        raw_fourcc = int(self.cap.get(cv2.CAP_PROP_FOURCC))
        actual_fourcc = ''.join(chr((raw_fourcc >> (8*i)) & 255) for i in range(4)).rstrip('\x00')
        if actual_width != int(width) or actual_height != int(height):
            self.cap.release()
            raise RuntimeError(
                f'DirectShow opened at {actual_width}x{actual_height}, '
                f'requested {width}x{height}'
            )

        self.actual = {
            'backend': 'dshow',
            'index': int(index),
            'name': target.get('name') or camera.get('name'),
            'width': actual_width,
            'height': actual_height,
            'fourcc': _canonical_fourcc(actual_fourcc),
            'fps': actual_fps,
        }
        self.auto_exposure = None
        self._condition = threading.Condition()
        self._packet = None
        self._sequence = 0
        self._error = None
        self._closed = False
        self._thread = threading.Thread(target=self._reader, daemon=True)
        self._thread.start()
        global _WINDOWS_ACTIVE_STREAM
        _WINDOWS_ACTIVE_STREAM = self

    def _reader(self):
        try:
            while not self._closed:
                with self.cap_lock:
                    ok, frame = self.cap.read()
                if not ok:
                    raise RuntimeError('DirectShow frame read failed')
                mono = time.monotonic()
                wall = datetime.now().astimezone()
                with self._condition:
                    self._sequence += 1
                    self._packet = (self._sequence, mono, wall, frame)
                    self._condition.notify_all()
        except Exception as exc:
            with self._condition:
                self._error = exc
                self._condition.notify_all()

    def get(self, after=None):
        with self._condition:
            while True:
                if self._error is not None:
                    raise self._error
                if self._packet is not None and (after is None or self._packet[0] > after):
                    return self._packet
                self._condition.wait(timeout=1.0)
                if self._closed:
                    raise RuntimeError('DirectShow stream is closed')

    def close(self):
        if self._closed:
            return
        self._closed = True
        with self._condition:
            self._condition.notify_all()
        try:
            with self.cap_lock:
                self.cap.release()
        finally:
            self._thread.join(timeout=2.0)
            global _WINDOWS_ACTIVE_STREAM
            if _WINDOWS_ACTIVE_STREAM is self:
                _WINDOWS_ACTIVE_STREAM = None


class _WindowsPreviewWindow:
    """Windows preview with application-level scaling in normal mode."""

    def __init__(self, name: str, fullscreen: bool = False):
        self.name = name
        self.fullscreen = bool(fullscreen)
        self._normal_size = None
        flags = cv2.WINDOW_AUTOSIZE
        if hasattr(cv2, "WINDOW_GUI_NORMAL"):
            flags |= cv2.WINDOW_GUI_NORMAL
        cv2.namedWindow(self.name, flags)
        if self.fullscreen:
            cv2.setWindowProperty(
                self.name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN
            )

    @staticmethod
    def _preview_size(frame_width: int, frame_height: int) -> tuple[int, int]:
        target_width = min(960, max(640, int(frame_width)))
        target_height = int(round(target_width * frame_height / frame_width))
        if target_height > 900:
            scale = 900.0 / target_height
            target_width = int(round(target_width * scale))
            target_height = 900
        return target_width, target_height

    @staticmethod
    def _resize_preview(frame, target_width: int, target_height: int):
        h, w = frame.shape[:2]
        if w == target_width and h == target_height:
            return frame
        interpolation = (
            cv2.INTER_AREA
            if target_width < w or target_height < h
            else cv2.INTER_LINEAR
        )
        return cv2.resize(
            frame,
            (target_width, target_height),
            interpolation=interpolation,
        )

    def show(self, image, lines=None, color=None):
        frame = image.copy()

        if lines:
            font = cv2.FONT_HERSHEY_SIMPLEX
            font_scale = 0.65
            thickness = 1
            pad = 8
            line_h = 31

            widths = []
            for line in lines:
                (tw, _th), _base = cv2.getTextSize(
                    str(line), font, font_scale, thickness
                )
                widths.append(tw)

            panel_w = min(
                frame.shape[1],
                (max(widths) if widths else 0) + 2 * pad,
            )
            panel_h = min(
                frame.shape[0],
                len(lines) * line_h + 2 * pad,
            )

            if panel_w > 0 and panel_h > 0:
                overlay = frame.copy()
                cv2.rectangle(
                    overlay,
                    (0, 0),
                    (panel_w - 1, panel_h - 1),
                    (0, 0, 0),
                    -1,
                )
                cv2.addWeighted(overlay, 0.55, frame, 0.45, 0, frame)

            for index, line in enumerate(lines):
                y = pad + 22 + index * line_h
                if y >= frame.shape[0]:
                    break
                cv2.putText(
                    frame,
                    str(line),
                    (pad, y),
                    font,
                    font_scale,
                    (255, 255, 255),
                    thickness,
                    cv2.LINE_AA,
                )

        if not self.fullscreen:
            h, w = frame.shape[:2]
            target_w, target_h = self._preview_size(w, h)
            frame = self._resize_preview(frame, target_w, target_h)
            self._normal_size = (target_w, target_h)

        cv2.imshow(self.name, frame)

    def _recreate(self, fullscreen: bool):
        try:
            cv2.destroyWindow(self.name)
            cv2.waitKey(1)
        except cv2.error:
            pass

        flags = cv2.WINDOW_NORMAL if fullscreen else cv2.WINDOW_AUTOSIZE
        if not fullscreen and hasattr(cv2, "WINDOW_GUI_NORMAL"):
            flags |= cv2.WINDOW_GUI_NORMAL
        cv2.namedWindow(self.name, flags)

        self.fullscreen = fullscreen
        if fullscreen:
            cv2.setWindowProperty(
                self.name, cv2.WND_PROP_FULLSCREEN, cv2.WINDOW_FULLSCREEN
            )

    def toggle_fullscreen(self):
        self._recreate(not self.fullscreen)

    def is_closed(self) -> bool:
        try:
            return cv2.getWindowProperty(self.name, cv2.WND_PROP_VISIBLE) < 1
        except cv2.error:
            raise  # GUI query failure is distinct from an intentional window close.

    def close(self):
        try:
            cv2.destroyWindow(self.name)
        except cv2.error:
            pass

def _windows_stream(camera=None):
    stream = _WINDOWS_ACTIVE_STREAM
    if stream is None or stream._closed:
        raise RuntimeError('DirectShow capture stream is not open')
    if camera is not None and stream.camera is not camera and stream.camera.get('key') != camera.get('key'):
        raise RuntimeError('DirectShow active stream does not match selected camera')
    return stream


def _windows_apply_settings(camera, settings, report=None):
    helper = _windows_helper()
    stream = _windows_stream(camera)
    cap = stream.cap
    capabilities = stream.capabilities
    expected = {}
    emit = report or (lambda _text: None)

    exposure = settings.get('exposure', {})
    auto = bool(exposure.get('auto', True))
    if auto:
        # Native auto/manual mode is set by device identity; it does not touch
        # the OpenCV capture object.
        helper.set_auto_exposure(camera, True)
        stream.auto_exposure = True
        expected['auto_exposure'] = True
    else:
        requested = exposure.get('exposure_ms')
        if requested is None:
            raise ValueError('Manual exposure requires exposure_ms')
        with stream.cap_lock:
            result = helper.set_exposure_ms(cap, float(requested), capabilities)
        stream.auto_exposure = False
        expected['auto_exposure'] = False
        expected['exposure_time_absolute'] = int(round(float(result['actual_ms']) * 10.0))
        if abs(float(result['actual_ms']) - float(requested)) > 1e-9:
            emit(
                f'Exposure quantized: requested {float(requested):g} ms, '
                f'actual {float(result["actual_ms"]):g} ms'
            )

    if 'gain' in exposure:
        with stream.cap_lock:
            actual_gain = helper.set_gain(cap, float(exposure['gain']), capabilities)
        expected['gain'] = int(actual_gain) if float(actual_gain).is_integer() else actual_gain

    white_balance = settings.get('white_balance', {})
    awb = bool(white_balance.get('auto', True))
    with stream.cap_lock:
        helper.set_auto_white_balance(cap, awb)
    expected['white_balance_automatic'] = 1 if awb else 0
    if not awb:
        mode = white_balance.get('manual_mode', 'ct')
        if mode != 'ct':
            raise ValueError('DirectShow backend supports manual WB by color temperature, not rgain/bgain')
        if 'ct_k' not in white_balance:
            raise ValueError('Manual white balance requires ct_k')
        with stream.cap_lock:
            actual_ct = helper.set_white_balance_temperature(cap, int(white_balance['ct_k']))
        expected['white_balance_temperature'] = actual_ct

    return expected


def _windows_read_controls(camera):
    helper = _windows_helper()
    stream = _windows_stream(camera)
    with stream.cap_lock:
        live = helper.read_runtime_controls(stream.cap, stream.capabilities)
    result = {}
    if live.get('exposure_ms') is not None:
        result['exposure_time_absolute'] = int(round(float(live['exposure_ms']) * 10.0))
    if live.get('gain_raw') is not None:
        gain = float(live['gain_raw'])
        result['gain'] = int(gain) if gain.is_integer() else gain
    if live.get('wb_temperature') is not None and float(live['wb_temperature']) >= 0:
        result['white_balance_temperature'] = int(round(float(live['wb_temperature'])))
    if live.get('auto_wb') is not None and float(live['auto_wb']) >= 0:
        result['white_balance_automatic'] = int(round(float(live['auto_wb'])))
    if stream.auto_exposure is not None:
        result['auto_exposure'] = bool(stream.auto_exposure)
    return result


def _windows_settle(stream, expected, show, minimum_time, minimum_frames, timeout):
    started = time.monotonic()
    deadline = started + timeout
    frames = 0
    last_sequence = 0
    while True:
        if time.monotonic() >= deadline:
            raise RuntimeError('Timed out while settling DirectShow camera')
        packet = stream.get(after=last_sequence)
        last_sequence = packet[0]
        frames += 1
        if show is not None:
            show(packet[3])
        elapsed = time.monotonic() - started
        if elapsed >= minimum_time and frames >= minimum_frames:
            return _windows_read_controls(stream.camera)


if sys.platform == 'win32':
    FrameStream = _WindowsFrameStream
    apply_settings = _windows_apply_settings
    read_controls = _windows_read_controls
    settle = _windows_settle


def resolution(text):
    try:
        w, h = map(int, text.lower().split('x'))
        if min(w, h) <= 0:
            raise ValueError()
        return {'width': w, 'height': h}
    except ValueError:
        raise argparse.ArgumentTypeError('Use WIDTHxHEIGHT with positive integers')


def parser():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--version', action='version', version=f'%(prog)s {VERSION}')
    p.add_argument('-i', '--interactive', action='store_true')
    p.add_argument('-o', '--output-dir', type=Path, default=Path('.'))
    p.add_argument('-d', '--datetime-dir', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('-N', '--name', help='capture session name')
    p.add_argument('--prefix')
    p.add_argument('--digits', type=int, choices=range(1, 7))
    p.add_argument('--start', type=int)
    p.add_argument('-f', '--force', action='store_true')
    p.add_argument('--once', action='store_true')
    p.add_argument('--absolute-paths', action='store_true')
    add_output_arguments(p, verbose_help="show configuration and metadata file details for every capture")
    p.add_argument('--config', type=Path)
    p.add_argument('--camera', help='VID:PID hardware key')
    p.add_argument('-n', '--camera-number', type=int, metavar='N', help='camera number in --list-cameras (starting at 1)')
    p.add_argument('--device', help='serial/by-id/device path on Linux; DirectShow index/name or PnP instance on Windows')
    p.add_argument('--list-cameras', action='store_true')
    p.add_argument('--list-modes', action='store_true')
    p.add_argument('--resolution', type=resolution)
    p.add_argument('--fourcc', type=str.upper)
    p.add_argument('--fps', type=float)
    p.add_argument('-e', '--exposure', type=float, help='manual exposure in milliseconds')
    p.add_argument('--auto-exposure', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('-g', '--gain', type=int)
    p.add_argument('-c', '--ct', type=int)
    p.add_argument('--rgain', type=float)
    p.add_argument('--bgain', type=float)
    p.add_argument('--auto-wb', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('-r', '--rotate', type=int, choices=(0, 90, 180, 270))
    p.add_argument('--grayscale', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--inverse', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--preview', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--preview-width',type=int,default=960,help='display width 64..3840, aspect preserved; source/save unchanged')
    p.add_argument('--preview-fps',type=float,default=10,help='display target 1..30 fps; independent of source --fps')
    p.add_argument('--preview-view',choices=('follow','fov','roi'),default='follow')
    p.add_argument('--fullscreen', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--text', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--format', choices=('jpg', 'png'))
    p.add_argument('--quality', type=int)
    p.add_argument('--artist', help='optional image author, or empty to disable artist.txt')
    p.add_argument('--copyright', help='optional image copyright notice')
    p.add_argument('--legacy-copyright', action=argparse.BooleanOptionalAction, default=None,
                   help='use Artist as Copyright when no independent notice is configured')
    p.add_argument('--csv', action=argparse.BooleanOptionalAction, default=None, help='one baseline JSON and per-image CSV metadata')
    roi = p.add_mutually_exclusive_group()
    roi.add_argument('--roi', type=Path)
    roi.add_argument('--fov', action='store_true')
    p.add_argument('--settle', type=float, default=.5)
    p.add_argument('--settle-frames', type=int, default=4)
    p.add_argument('--settle-timeout', type=float, default=8)
    return p


def get_path(mapping, path, default=MISSING):
    for part in path.split('.'):
        if not isinstance(mapping, dict) or part not in mapping:
            return default
        mapping = mapping[part]
    return mapping


def set_path(mapping, path, value):
    parts = path.split('.')
    for part in parts[:-1]:
        mapping = mapping.setdefault(part, {})
    mapping[parts[-1]] = value


class Questions:
    def __init__(self, interactive, reporter):
        self.interactive, self.reporter = interactive, reporter
        self.overrides = []

    def ask(self, label, current=MISSING, fallback='', convert=str, valid=None, optional=False, setting=''):
        default = fallback if current is MISSING else current
        prompt = self.interactive or (current is MISSING and not optional)
        while True:
            if prompt:
                if not sys.stdin.isatty():
                    raise ValueError(f'Missing input for {setting or label}; provide it in JSON or CLI (no interactive terminal)')
                if isinstance(default, bool):
                    hint = 'Y/n' if default else 'y/N'
                elif setting == 'resolution' and isinstance(default, dict):
                    hint = f'{default["width"]}x{default["height"]}'
                elif isinstance(default, float):
                    hint = f'{default:g}'
                else:
                    hint = json.dumps(default, ensure_ascii=False) if isinstance(default, dict) else str(default)
                raw = input(f'{label} [{hint}]: ').strip()
                if raw == '':
                    value = default
                elif isinstance(default, bool):
                    if raw.lower() not in ('y', 'yes', 'n', 'no'):
                        self.reporter.write('Enter y or n.')
                        continue
                    value = raw.lower() in ('y', 'yes')
                else:
                    try:
                        value = convert('' if raw == '""' else raw)
                    except (ValueError, argparse.ArgumentTypeError):
                        self.reporter.write('Invalid value; try again.')
                        continue
            else:
                value = default
            try:
                if isinstance(default, bool) and type(value) is not bool:
                    raise ValueError('Expected a boolean value')
                if valid:
                    valid(value)
            except (ValueError, TypeError) as exc:
                if not prompt:
                    raise
                self.reporter.write(exc)
                continue
            if prompt:
                self.overrides.append({'setting': setting or label, 'source': 'interactive', 'value': value})
            return value


def in_range(low, high, integer=False):
    def validate(value):
        if isinstance(value, bool) or not isinstance(value, (float, int)) or not math.isfinite(value) or not low <= value <= high or integer and int(value) != value:
            raise ValueError(f'Enter a value in {low}..{high}' + (' (integer)' if integer else ''))
    return validate


def one_of(values):
    def validate(value):
        if value not in values:
            raise ValueError('Choose one of: ' + ', '.join(map(str, values)))
    return validate


def choose_camera(cameras, args, q, tree):
    if args.camera:
        cameras = [c for c in cameras if c['key'] == args.camera.lower()]
    if args.device:
        if sys.platform == 'win32':
            wanted = str(args.device).casefold()
            matched = []
            for c in cameras:
                target = usb.get_capture_target(c)
                candidates = {
                    str(c.get('instance_id') or '').casefold(),
                    str(c.get('name') or '').casefold(),
                }
                if target:
                    candidates.add(str(target.get('index')).casefold())
                    candidates.add(str(target.get('name') or '').casefold())
                if wanted in candidates:
                    matched.append(c)
            cameras = matched
        else:
            cameras = [c for c in cameras if args.device in (c.get('serial'), c.get('by_id'), c.get('path'), c.get('device')) or (args.device.startswith('/') and c.get('device') and Path(args.device).resolve() == Path(c['device']).resolve())]
    if sys.platform == 'win32':
        cameras = [c for c in cameras if usb.get_capture_target(c) is not None]
    if not cameras:
        if sys.platform == 'win32':
            raise ValueError('No matching DirectShow USB capture camera found; check FFmpeg/device mapping and camera connection')
        raise ValueError('No matching USB capture camera found; check v4l2-ctl and camera connection')
    if args.camera_number is not None:
        if not 1 <= args.camera_number <= len(cameras):
            raise ValueError(f'Camera number must be between 1 and {len(cameras)}')
        return cameras[args.camera_number - 1]
    preferred = [c for c in cameras if c['key'] in tree['cameras']]
    if not q.interactive and len(preferred) == 1:
        return preferred[0]
    for i, c in enumerate(cameras, 1):
        if sys.platform == 'win32':
            target = usb.get_capture_target(c) or {}
            q.reporter.write(
                f'{i}: {c["name"]}  {c["key"]}  '
                f'DirectShow {target.get("index", "n/a")}'
            )
        else:
            q.reporter.write(f'{i}: {c["name"]}  {c["key"]}  serial {c.get("serial") or "n/a"}')
    chosen = q.ask('Camera', 1 if len(cameras) == 1 else MISSING, 1, int, in_range(1, len(cameras), True), setting='camera')
    return cameras[chosen-1]


def configure(args, report):
    from camera_shared.config_discovery import camera_tree,select_roi
    cwd = Path.cwd()
    args.output_dir = args.output_dir.expanduser().resolve()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    tree, provenance, _ = camera_tree(start=cwd, explicit=args.config, builtins=False)
    selector=tree.pop('selector',{})
    if args.camera is None:args.camera=selector.get('key')
    if args.device is None:args.device=selector.get('device') or selector.get('by_id') or selector.get('serial')
    for item in provenance:report.write('Camera config: '+item['path']+(' [legacy]' if item['legacy'] else ''))
    q = Questions(args.interactive, report)
    camera = choose_camera(usb.discover_cameras(), args, q, tree)
    key = camera['key']
    settings = deep_merge(tree['defaults'], tree['cameras'].get(key, {}))
    settings['name'] = settings.get('name', camera['name'])
    tree['defaults'].pop('resolution',None)
    reference = get_camera_defaults('usb', key)
    capture = deepcopy(tree.get('capture', {}))
    if sys.platform == 'win32':
        controls = _windows_controls(camera)
    else:
        controls = usb.get_controls(camera)
    modes = usb.get_modes(camera)
    modes = [m for m in modes if m.get('pixel_format') in ('YUYV', 'MJPG') and m.get('fps')]
    if not modes:
        raise ValueError('Camera has no supported discrete YUYV/MJPG capture modes')
    if args.list_modes:
        for mode in modes:
            report.write(f'{mode["width"]}x{mode["height"]} {mode["pixel_format"]}: {mode["fps"]} fps')
        return None
    mapping = {'datetime_dir': 'still.datetime_dir', 'name':'still.name', 'prefix':'still.prefix', 'digits':'still.digits', 'start':'still.start', 'artist':'artist', 'copyright':'copyright', 'legacy_copyright':'legacy_copyright', 'preview':'preview.enabled', 'fullscreen':'preview.fullscreen', 'text':'preview.text'}
    for arg, path in mapping.items():
        value = getattr(args, arg)
        if value is not None:
            set_path(capture, path, value)
            q.overrides.append({'setting':'capture.'+path, 'source':'cli', 'argument':'--'+arg.replace('_','-'), 'value':value})
    if args.csv is not None:
        set_path(capture, 'still.metadata_mode', 'csv' if args.csv else 'json')
        q.overrides.append({'setting':'capture.still.metadata_mode','source':'cli','argument':'--csv' if args.csv else '--no-csv','value':'csv' if args.csv else 'json'})
    mapping = {'resolution':'resolution', 'fourcc':'stream.fourcc', 'fps':'stream.fps', 'exposure':'exposure.exposure_ms', 'gain':'exposure.gain', 'auto_exposure':'exposure.auto', 'auto_wb':'white_balance.auto', 'ct':'white_balance.ct_k', 'rgain':'white_balance.rgain', 'bgain':'white_balance.bgain', 'rotate':'transforms.rotate', 'grayscale':'transforms.grayscale', 'inverse':'transforms.inverse', 'format':'image.format', 'quality':'image.quality'}
    if args.exposure is not None and args.auto_exposure is not True:
        set_path(settings, 'exposure.auto', False)
    if args.ct is not None and (args.rgain is not None or args.bgain is not None):
        raise ValueError('CT and red/blue gains are alternative WB methods')
    if args.ct is not None:
        settings['white_balance'] = {'auto':False, 'manual_mode':'ct'}
    if args.rgain is not None or args.bgain is not None:
        if args.rgain is None or args.bgain is None:
            raise ValueError('--rgain and --bgain must be supplied together')
        settings['white_balance'] = {'auto':False, 'manual_mode':'gains'}
    for arg, path in mapping.items():
        value = getattr(args, arg)
        if value is not None:
            set_path(settings, path, value)
            q.overrides.append({'setting':'cameras.'+key+'.'+path, 'source':'cli', 'argument':'--'+arg.replace('_','-'), 'value':value})

    def field(root, defaults, path, label, convert=str, valid=None, optional=False):
        value = q.ask(label, get_path(root, path), get_path(defaults, path, ''), convert, valid, optional, path)
        set_path(root, path, value)
        return value

    report.write('Output settings')
    capture['artist'], _ = resolve_attribution(capture.get('artist'), '')
    field(capture, CAPTURE_DEFAULTS, 'still.datetime_dir', 'Create datetime directory')
    for path, label in (('still.name','Session name'), ('still.prefix','Image prefix'), ('artist','Artist')):
        field(capture, CAPTURE_DEFAULTS, path, label, valid=validate_filename_part if path.startswith('still.') else None, optional=True)
    field(capture, CAPTURE_DEFAULTS, 'still.metadata_mode', 'Metadata mode (json/csv)', str, one_of(('json','csv')), optional=True)
    digits = field(capture, CAPTURE_DEFAULTS, 'still.digits', 'Number of digits (1-6)', int, in_range(1,6,True))
    field(capture, CAPTURE_DEFAULTS, 'still.start', f'First image number (0-{10**digits-1})', int, in_range(0,10**digits-1,True))
    fmt = field(settings, reference or {'image':{'format':'jpg'}}, 'image.format', 'Image format (jpg/png)', str, one_of(('jpg','png')))
    if fmt == 'jpg':
        field(settings, {'image':{'quality':90}}, 'image.quality', 'JPEG quality (1-100)', int, in_range(1,100,True))
    else:
        settings.setdefault('image', {}).setdefault('quality',90)

    report.write('Camera settings')
    sizes = sorted({(m['width'],m['height']) for m in modes}, key=lambda v:v[0]*v[1], reverse=True)
    report.write('Resolutions: ' + ', '.join(f'{w}x{h}' for w,h in sizes))
    default_size = reference.get('resolution', {'width':sizes[0][0], 'height':sizes[0][1]})
    if (default_size['width'],default_size['height']) not in sizes:
        default_size = {'width':sizes[0][0], 'height':sizes[0][1]}
    def valid_size(v):
        if (v.get('width'),v.get('height')) not in sizes:
            raise ValueError('Select a supported resolution')
    size = q.ask('Capture resolution (WIDTHxHEIGHT)', get_path(settings,'resolution'), default_size, resolution, valid_size, setting='resolution')
    settings['resolution'] = size
    formats = sorted({m['pixel_format'] for m in modes if m['width']==size['width'] and m['height']==size['height']}, reverse=True)
    fourcc = field(settings, {'stream':{'fourcc': 'YUYV' if 'YUYV' in formats else formats[0]}}, 'stream.fourcc', 'Pixel format ('+'/'.join(formats)+')', str.upper, one_of(formats))
    rates = sorted({float(f) for m in modes if m['width']==size['width'] and m['height']==size['height'] and m['pixel_format']==fourcc for f in m['fps']})
    preferred_rate = min(rates, key=lambda f:abs(f-30))
    field(settings, {'stream':{'fps':preferred_rate}}, 'stream.fps', 'Stream FPS ('+'/'.join(f'{f:g}' for f in rates)+')', float, one_of(rates))
    names = control_names(controls)
    exp = settings.setdefault('exposure', {})
    if names['ae']:
        auto = field(settings, {'exposure':{'auto':True}}, 'exposure.auto', 'Auto exposure')
    else:
        auto = exp['auto'] = False
    if not auto:
        if not names['exposure']:
            raise ValueError('Camera has no supported manual exposure control')
        def valid_exposure(v):
            if sys.platform == 'win32':
                _windows_validate_exposure(camera, v)
                return
            if not isinstance(v, (int,float)) or not math.isfinite(v) or v <= 0:
                raise ValueError('Exposure must be positive and finite')
            validate_control(controls, names['exposure'], v*10)
        field(settings, {'exposure':{'exposure_ms':20}}, 'exposure.exposure_ms', 'Exposure time (ms)', float, valid_exposure)
    if names['gain'] and 'inactive' not in controls[names['gain']].get('flags',[]):
        field(settings, {'exposure':{'gain':controls[names['gain']].get('default',0)}}, 'exposure.gain', 'Gain', int, lambda v:validate_control(controls,names['gain'],v))
    elif sys.platform == 'win32' and 'gain' in exp:
        if args.gain is not None:
            raise ValueError('Selected DirectShow camera does not expose a manually lockable gain control')
        report.write('Fixed gain removed: DirectShow camera exposes gain as automatic-only or unsupported.')
        exp.pop('gain', None)
    wb = settings.setdefault('white_balance', {})
    wb_auto = field(settings, {'white_balance':{'auto':True}}, 'white_balance.auto', 'Auto white balance') if names['awb'] else wb.setdefault('auto',False)
    if not wb_auto:
        methods = (['ct'] if names['ct'] else []) + (['gains'] if names['r'] and names['b'] else [])
        if not methods:
            raise ValueError('Camera has no manual WB controls supported by this program')
        inferred = wb.get('manual_mode', 'ct' if 'ct_k' in wb else 'gains' if 'rgain' in wb else MISSING)
        method = q.ask('Manual WB control ('+'/'.join(methods)+')', inferred if len(methods)>1 else methods[0], methods[0], str, one_of(methods), setting='white_balance.manual_mode') if len(methods)>1 else methods[0]
        wb['manual_mode'] = method
        fields = [('ct_k','ct','Color temperature (K)')] if method=='ct' else [('rgain','r','Red gain (native units)'),('bgain','b','Blue gain (native units)')]
        for name in (('rgain','bgain') if method=='ct' else ('ct_k',)):
            wb.pop(name,None)
        for name, control, label in fields:
            info = controls[names[control]]
            field(settings, {'white_balance':{name:info.get('default', info.get('value',1))}}, 'white_balance.'+name, label, int, lambda v,n=names[control]:validate_control(controls,n,v))
    transforms = settings.setdefault('transforms', {})
    if 'rotate' not in transforms and 'rotation' in settings.get('geometry', {}):
        transforms['rotate'] = settings['geometry']['rotation']
    for name,label in (('rotate','Clockwise rotation (0/90/180/270)'),('grayscale','Grayscale'),('inverse','Inverse')):
        field(settings, {'transforms':TRANSFORM_DEFAULTS}, 'transforms.'+name, label, int if name=='rotate' else str, one_of((0,90,180,270)) if name=='rotate' else None)

    selected=select_roi(size['width'],size['height'],start=cwd,explicit=args.roi,
                        embedded=settings.get('roi'),required=args.roi is not None)
    provenance.append({'role':'roi_resource',**selected.summary()})
    resolved=selected.data
    if selected.reason:report.write('ROI '+selected.status+': '+selected.reason)
    use=False
    if not args.fov and resolved is not None and settings.get('use_roi') is not False:
        use=q.ask('Use ROI',settings.get('use_roi',True),True,setting='use_roi')
    settings['use_roi']=use
    if use:settings['roi']=resolved
    else:settings.pop('roi',None);resolved=None;report.write('ROI disabled: full FOV')
    enabled = field(capture, CAPTURE_DEFAULTS, 'preview.enabled', 'Show preview')
    if enabled:
        field(capture, CAPTURE_DEFAULTS, 'preview.fullscreen', 'Fullscreen')
        field(capture, CAPTURE_DEFAULTS, 'preview.text', 'Show text')
    else:
        capture['preview'].setdefault('fullscreen',False)
        capture['preview'].setdefault('text',True)
    capture['artist'], capture['copyright'] = resolve_attribution(
        capture['artist'], capture.get('copyright'), legacy_copyright=capture.get('legacy_copyright', False))
    tree['capture'] = capture
    tree['cameras'][key] = settings
    validate_config(tree, 'usb', resolved=False)
    if sys.platform.startswith('linux'):
        requested_controls(settings, controls)
    mode = select_mode(modes, settings)
    return tree, camera, settings, resolved, mode, provenance, q


def bounds_of(roi):
    if roi is None:
        return None
    a = roi['roi']['absolute']
    return tuple(a[k] for k in ('x0','y0','width','height'))


def display_image(frame, settings, bounds, roi_view):
    if bounds and roi_view:
        image = crop_image(frame,bounds)
    else:
        image = frame.copy()
        if bounds:
            x,y,w,h=bounds
            cv2.rectangle(image,(x,y),(x+w-1,y+h-1),(0,255,0),2)
    return transform_image(image,settings['transforms'],settings.get('geometry'))


def terminal_reader(events):
    while True:
        line = sys.stdin.readline()
        if not line:
            events.put('q')
            return
        command = line.strip().lower()
        if command == '':
            events.put('capture')
        elif command == 'q':
            events.put('q')
        elif command in ('status','status verbose','preview status'):
            events.put(command)
        elif command == 'r':
            events.put('rotate')
        else:
            events.put('ignore')


def preview_options(args, settings, roi, report):
    from camera_shared import preview_controls as ui
    w=ui.width(args.preview_width);fps=ui.rate(args.preview_fps);view=args.preview_view
    if view=='roi' and roi is None:
        report.write('ROI unavailable; preview remains FOV');view='fov'
    r=settings['resolution'];rw,rh=r['width'],r['height']
    rotate=settings.get('transforms',{}).get('rotate',0)
    for a,b in ([(roi['roi']['absolute']['width'],roi['roi']['absolute']['height'])] if roi and view!='fov' else [(rw,rh)]):
        if rotate in (90,270):a,b=b,a
        ui.dimensions(a,b,w)
    return dict(width=w,fps=fps,view=view)


def ui_summary(camera, mode, capture, roi, preview, sources, *, settings=None,verbose=False):
    from camera_shared.preview_controls import render,controls
    files = [source for source in sources if source.get('role') != 'roi_resource']
    roi_resource = next((source for source in sources if source.get('role') == 'roi_resource'), None)
    return render({'CONFIG':dict(camera='configuration file and CLI' if files else 'built-in/CLI',
                                 roi='active ROI' if roi else 'FOV (full field of view)'),
        'SOURCE':dict(camera=camera['name'],mode=f'{mode[0]}x{mode[1]} {mode[2]} @{mode[3]:g} fps',**controls(settings or {})),
        'PREVIEW':dict(enabled=capture['preview']['enabled'],**preview),
        'SAVING':dict(view='roi' if roi else 'fov',kind='direct still'),
        'MOTION':dict(configured=False), 'PROGRAM':dict(state='not supported (direct still)')},verbose=verbose,provenance=dict(files=files,roi=roi_resource))


def run(args, report):
    if not (sys.platform.startswith('linux') or sys.platform == 'win32'):
        raise RuntimeError('USB capture is supported on Linux/V4L2 and Windows/DirectShow')
    if args.list_cameras:
        index = 0
        for c in usb.discover_cameras():
            if sys.platform == 'win32':
                target = usb.get_capture_target(c)
                if target is None:
                    report.write(f'{c["key"]} {c["name"]} DirectShow unavailable')
                else:
                    index += 1
                    report.write(
                        f'{index}: {c["key"]} {c["name"]} DirectShow {target.get("index")} '
                        f'{target.get("name")}'
                    )
            else:
                index += 1
                report.write(f'{index}: {c["key"]} {c["name"]} serial {c.get("serial")} device {report.path(c["device"])}')
        return 0
    for value in (args.settle, args.settle_timeout):
        if not math.isfinite(value) or value <= 0:
            raise ValueError('Settling times must be positive and finite')
    if args.settle_timeout <= args.settle or args.settle_frames < 1:
        raise ValueError('Invalid settling limits')
    configured = configure(args,report)
    if configured is None:
        return 0
    tree,camera,settings,roi,mode,sources,q = configured
    capture = tree['capture']
    display=preview_options(args,settings,roi,report)
    report.write(ui_summary(camera,mode,capture,roi,display,sources,settings=settings,verbose=args.verbose))
    still = capture['still']
    session_id, directory, log = create_session_paths(args.output_dir,still,force=args.force)
    source_records = [
        item.get('source') if item.get('role') == 'roi_resource' else item for item in sources
    ]
    portable_sources = portable_config_sources(filter(None, source_records), root=directory)
    fmt = settings['image']['format']
    found = existing_numbers(directory,still,fmt)
    if not args.force and found and max(found) >= still['start']:
        suggested = max(found)+1
        if suggested >= 10**still['digits']:
            raise ValueError('Selected number range is full; choose more digits, a different prefix or output directory')
        report.write(f'Found {len(found)} matching images. Highest number: {max(found):0{still["digits"]}d}')
        still['start'] = Questions(True,report).ask('Start number',suggested,suggested,int,in_range(suggested,10**still['digits']-1,True),setting='capture.still.start')
        q.overrides.append({'setting':'capture.still.start','source':'interactive','value':still['start']})
    if not args.force:
        import re
        pattern = re.compile(r'usbcam-' + re.escape(session_id) + r'_(\d{' + str(still['digits']) + r'})\.json$')
        for path in directory.iterdir():
            match = pattern.fullmatch(path.name)
            if match and int(match[1]) >= still['start']:
                raise FileExistsError('Snapshot number range conflicts with an existing session; use a new datetime directory')
    report.attach(log)
    report.write(f'camera-usb.py {VERSION}')
    report.write('Session: '+session_id)
    report.write('Output: '+report.path(directory))
    report.write('First image: '+image_name(still['start'],still,fmt))
    if sys.platform == 'win32':
        target = usb.get_capture_target(camera) or {}
        report.write(
            'Camera: '+camera['key']+' '+camera.get('name','')+
            f' DirectShow {target.get("index", "n/a")}'
        )
    else:
        report.write('Camera: '+camera['key']+' serial '+str(camera.get('serial')))
    if args.verbose:
        report.write('Requested settings: '+json.dumps(settings, ensure_ascii=False))
    if args.debug:
        report.write('Backend: DirectShow' if sys.platform == 'win32' else 'Backend: V4L2')
    for override in q.overrides:
        report.write('Override: '+json.dumps(override,ensure_ascii=False))
    bounds = bounds_of(roi)
    window = None
    stream = None
    pending = None
    exit_after_save = False
    jobs = queue.Queue()
    events = queue.Queue()
    number = still['start']
    csv_meta = f'usbcam-{session_id}_{number:0{still["digits"]}d}.json'
    csv_state = {'filename': csv_meta[:-5]+'.csv', 'committed':False} if still['metadata_mode']=='csv' else None
    roi_view = display['view']!='fov'
    last_display=-math.inf
    text = capture['preview']['text']
    status, status_until = 'SETTLING', 0
    started = datetime.now().astimezone()
    ready_wall = None
    ready_mono = None
    last_capture_key = -math.inf
    key_latched = False
    last_frame_sequence = 0
    metadata_info_shown = False
    failed_shots=0;shot_attempt=0;terminal_started=False

    def ensure_terminal():
        nonlocal terminal_started
        if not terminal_started and not args.once and sys.stdin.isatty():
            threading.Thread(target=terminal_reader,args=(events,),daemon=True).start()
            terminal_started=True

    def preview_failed(error):
        nonlocal window
        old=window;window=None;capture['preview']['enabled']=False
        if old:
            try:old.close()
            except cv2.error:pass
        report.write('Preview unavailable; still capture continues: '+str(error))
        ensure_terminal()

    def render(frame,lines,color=None):
        if window:
            try:window.show(display_image(frame,settings,bounds,roi_view),lines,color)
            except (cv2.error,ValueError) as exc:preview_failed(exc)

    def poll_preview(delay=1):
        if window:
            try:return cv2.waitKey(delay)
            except cv2.error as exc:preview_failed(exc)
        return -1

    def preview_closed():
        if not window:return False
        try:return window.is_closed()
        except cv2.error as exc:
            preview_failed(exc);return False

    def shot_failure(category,error,name,*,continued,attempt):
        nonlocal failed_shots
        failed_shots+=1
        report.write('Shot failure: '+json.dumps(dict(timestamp=datetime.now().astimezone().isoformat(),
            attempt=attempt,number=number,output=str(directory/name),category=category,reason=str(error),
            continued=continued,status='failed',failed_shots=failed_shots),ensure_ascii=False))

    def show(frame):
        nonlocal last_display
        if window:
            if time.monotonic()-last_display<1/display['fps']:return
            last_display=time.monotonic()
            render(frame,[f'{number:0{still["digits"]}d} SETTLING...'] if text else [],(0,200,255))
            key=poll_preview()&255
            if preview_closed():
                report.write('Exit requested: preview window closed during settling.')
                raise KeyboardInterrupt()
            if key in (27,ord('q'),ord('Q')):
                report.write('Exit requested: Esc/Q during settling.')
                raise KeyboardInterrupt()

    def save_job(image, snapshot, name, meta):
        category='encode'
        try:
            received = snapshot['session']['capture']
            metadata = capture_metadata(
                software=f'camera-usb.py {VERSION}', acquired_at=received['frame_received_at'],
                camera={'model': camera['name']}, session_id=session_id, number=received['number'])
            encoded = encode_image(image, fmt, settings['image'].get('quality', 90), capture['artist'],
                                   metadata=metadata, copyright=capture['copyright'])
            category='transaction'
            result = save_capture(directory,name,meta,encoded,snapshot,args.force,csv_state=csv_state)
            jobs.put((True,result,None))
        except Exception as exc:
            jobs.put((False,{'category':category},exc))

    try:
        if capture['preview']['enabled']:
            preview_class = _WindowsPreviewWindow if sys.platform == 'win32' else PreviewWindow
            try:
                window = preview_class('USB still camera',capture['preview']['fullscreen'])
                if sys.platform != 'win32':window.display_width=display['width']
            except cv2.error as exc:preview_failed(exc)
        stream = FrameStream(camera,mode)
        stream.get()
        expected = apply_settings(camera,settings,report.write)
        readback = settle(stream,expected,show,args.settle,args.settle_frames,args.settle_timeout)
        for name,value in expected.items():
            if readback.get(name) != value:
                report.write(f'Control readback: requested {name}={value}, actual={readback.get(name)}')
        ready_wall,ready_mono = datetime.now().astimezone(),time.monotonic()
        report.write('Readback: '+json.dumps(readback))
        if window:
            report.write('Capture area: '+('ROI' if bounds else 'full FOV')+'; V changes the preview view only.')
            report.write('Camera ready. Space/Enter=capture; Esc/Q=exit; V=ROI/FOV; R=rotate; T=text; F=fullscreen; S=status')
        else:
            report.write('Capture area: '+('ROI' if bounds else 'full FOV'))
            if not args.once:
                if not sys.stdin.isatty():
                    raise ValueError('Use --once for unattended capture without a terminal')
                report.write('Camera ready. Enter=capture; R + Enter=rotate; q + Enter=exit; status + Enter=summary')
                ensure_terminal()
        if not window:ensure_terminal()
        status = 'READY'
        once_pending = args.once
        last_readback_poll = time.monotonic()
        while True:
            try:packet = stream.get(after=last_frame_sequence)
            except (RuntimeError,TimeoutError) as exc:
                healthy=getattr(stream,'error',None) is None
                if hasattr(stream,'thread'):healthy=healthy and stream.thread.is_alive()
                if hasattr(stream,'cap'):healthy=healthy and stream.cap.isOpened()
                if not healthy or not (isinstance(exc,TimeoutError) or 'Timed out waiting for a fresh camera frame' in str(exc)):raise
                try:requested=events.get_nowait()
                except queue.Empty:requested=None
                if requested=='q':return 0
                if requested=='capture' or once_pending:
                    shot_attempt+=1
                    shot_failure('acquisition',exc,image_name(number,still,fmt),continued=not args.once,attempt=shot_attempt)
                    once_pending=False
                    if args.once:return 1
                else:report.write('Frame unavailable; owner remains alive, waiting for next normal frame: '+str(exc))
                continue
            last_frame_sequence = packet[0]
            frame = packet[3]
            now = time.monotonic()
            if pending is not None:
                try:
                    ok,saved,error = jobs.get_nowait()
                except queue.Empty:
                    pass
                else:
                    pending['thread'].join()
                    wall = pending['wall']
                    elapsed = pending['mono']-ready_mono
                    name = pending['name']
                    shape = pending['shape']
                    result_text = 'OK' if ok else 'ERROR: '+str(error)
                    # Full date/time in both outputs avoids ambiguity at midnight.
                    rotation = int(pending.get('rotate', 0)) % 360
                    report.write(f'{number:0{still["digits"]}d}  {wall.isoformat(timespec="milliseconds")}  +{elapsed:.3f} s  {report.path(directory/name)}  {shape[1]}x{shape[0]}  R: {rotation}°  {result_text}')
                    if ok:
                        if args.verbose or not metadata_info_shown:
                            report.write(('CSV: '+report.path(directory/csv_state['filename'])+'; baseline: ' if csv_state is not None else 'Snapshot: ')+report.path(directory/pending['meta']))
                            metadata_info_shown = True
                        status,status_until = 'SAVED',now+1
                        number += 1
                    else:
                        from capture_common.robustness import require_usable_output
                        safe=True
                        try:require_usable_output(ValueError(str(error)) if isinstance(error,cv2.error) else error,directory,attempted_path=directory/name)
                        except Exception:safe=False
                        shot_failure(saved['category'],error,name,continued=safe and not args.once and not exit_after_save,attempt=pending['attempt'])
                        status,status_until = 'ERROR',math.inf
                        if not safe:
                            pending=None
                            raise error
                    pending = None
                    # Discard terminal captures typed while saving.
                    while not events.empty():
                        if events.get() == 'q':
                            exit_after_save=True
                    if args.once or exit_after_save:
                        report.write('Exit: --once completed.' if args.once else 'Exit: pending capture finished after exit request.')
                        if window:
                            render(frame,[result_text] if text else [],(0,220,0) if ok else (0,0,255))
                            poll_preview(300)
                        return 0 if ok else 1
            if pending is None and now-last_readback_poll >= 1.0:
                readback=read_controls(camera)
                last_readback_poll=now
            limit = number >= 10**still['digits']
            if pending is None and now > status_until:
                status = 'NUMBER LIMIT' if limit else 'READY'
            key = -1
            if window:
                lines=[]
                if text:
                    counter = f'NEXT {number:0{still["digits"]}d}' if not limit else 'NUMBER LIMIT'
                    if status in ('SAVED','SAVING'):
                        counter = f'{number-1 if status=="SAVED" else number:0{still["digits"]}d}'
                    save_w, save_h = bounds[2:] if bounds else frame.shape[1::-1]
                    if settings['transforms']['rotate'] in (90,270):
                        save_w, save_h = save_h, save_w
                    view_save = f'View: {"ROI" if bounds and roi_view else "FOV"} | Save: {"ROI" if bounds else "FOV"} {save_w}x{save_h}'
                    lines=[f'{counter} | {status}',f'{mode[0]}x{mode[1]} {mode[2]} @ {mode[3]:g} nominal fps | rotate {settings["transforms"]["rotate"]}', view_save, 'Space/Enter capture | R rotate | V ROI/FOV | T text | F fullscreen | Esc/Q exit']
                    raw_exp = readback.get('exposure_time_absolute',readback.get('exposure_absolute'))
                    ae_value = readback.get('auto_exposure',readback.get('exposure_auto','n/a'))
                    ae_on = ae_value in (1, True, '1', 'true', 'True', 3)
                    if ae_on:
                        exposure_display = 'AE Auto'
                    elif raw_exp is not None:
                        exposure_display = f'EXP {raw_exp/10:g} ms'
                    else:
                        exposure_display = 'EXP n/a'

                    awb_value = readback.get('white_balance_automatic',readback.get('white_balance_temperature_auto','n/a'))
                    awb_on = awb_value in (1, True, '1', 'true', 'True')
                    ct_value = readback.get('white_balance_temperature')
                    if awb_on:
                        wb_display = 'AWB Auto'
                    elif ct_value is not None:
                        wb_display = f'CT {ct_value} K'
                    else:
                        wb_display = 'WB n/a'

                    gain_value = readback.get("gain", "n/a")
                    lines.insert(2, f'{exposure_display} | Gain {gain_value} | {wb_display}')
                color = (0,200,255) if pending else (0,220,0) if status=='SAVED' else (0,0,255) if status=='ERROR' else None
                if now-last_display>=1/display['fps']:
                    render(frame,lines,color);last_display=now
                key=poll_preview()
                if key >= 0:
                    key &= 255
                if preview_closed():
                    report.write('Exit requested: preview window closed.')
                    key=ord('q')
            else:
                time.sleep(.005)
            if key in (27,ord('q'),ord('Q')):
                report.write('Exit: preview exit event; finishing pending capture.' if pending else 'Exit: preview exit event.')
                if pending:
                    exit_after_save=True
                else:
                    return 0
            command=None
            try:
                command=events.get_nowait()
            except queue.Empty:
                pass
            if command in ('status','status verbose','preview status') or key in (ord('s'),ord('S')):
                current=dict(display,effective_view='roi' if bounds and roi_view else 'fov',display_fault=getattr(window,'display_error',None))
                report.write(ui_summary(camera,mode,capture,roi,current,sources,settings=settings,verbose=command=='status verbose'))
                report.write(f'Failed shots: {failed_shots}')
            if command=='q':
                report.write('Exit requested: terminal q or end of input.')
                if pending:
                    exit_after_save=True
                else:
                    return 0
            if command=='rotate' and pending is None:
                t=settings['transforms']
                t['rotate']=(t['rotate']+90)%360
                q.overrides.append({'setting':'transforms','source':'terminal','value':deepcopy(t)})
                report.write(f'Rotate: {t["rotate"]}°')
            capture_key=key in (10,13,32)
            # HighGUI exposes key repeats but no key-up. Require a quiet period
            # before another capture so OS auto-repeat is suppressed.
            trigger = capture_key and not key_latched
            if capture_key:
                key_latched=True
                last_capture_key=now
            elif now-last_capture_key > .8:
                key_latched=False
            trigger = trigger or command=='capture' or once_pending
            if trigger and pending is None and not limit:
                once_pending=False
                shot_attempt+=1
                name=image_name(number,still,fmt)
                stem=f'{session_id}_{number:0{still["digits"]}d}'
                meta=csv_meta if csv_state is not None else f'usbcam-{stem}.json'
                try:
                    settings['transforms']['rotate'] %=360
                    # Copy the exact displayed source packet, excluding all overlays.
                    image=transform_image(crop_image(frame,bounds),settings['transforms'],settings.get('geometry')).copy()
                    capture['preview']['text']=text
                    capture['preview']['fullscreen']=window.fullscreen if window else False
                    snapshot=committed_config(tree,'usb',tool='camera-usb.py',stem=stem,hardware_key=camera['key'])
                    snapshot['general']['output_dir'] = '.'
                    snapshot['defaults']={}
                    # Materialize every hardware branch; disable never retains ROI.
                    for k,v in tree['cameras'].items():
                        settings_copy = deep_merge(tree['defaults'], v)
                        if 'roi' in settings_copy:
                            settings_copy['roi'] = portable_roi(settings_copy['roi'])
                        snapshot['cameras'][k] = settings_copy
                    snapshot['config_meta'].update({'tool_version':VERSION,'sources':portable_sources,'overrides':deepcopy(q.overrides),'path_style':'dataset-relative'})
                    actual_roi={'enabled':bounds is not None}
                    if roi:
                        actual_roi.update(roi['roi']['absolute'])
                        actual_roi['mapping']=roi['selection']['mapping']
                        actual_roi['parity_adjusted']=roi['selection']['adjusted']
                    # Show acknowledgement before any V4L2 or disk operation.
                    if window:
                        render(frame,[f'{number:0{still["digits"]}d} SAVING...'] if text else [],(0,200,255))
                        poll_preview()
                    # Readback is a fresh observation, not claimed sensor exposure metadata.
                    readback=read_controls(camera)
                    snapshot['session'].update({'id':session_id,'started_at':started.isoformat(),'ready_at':ready_wall.isoformat(),'capture':{'attempt':shot_attempt,'failed_shots':failed_shots,'number':number,'number_text':f'{number:0{still["digits"]}d}','frame_received_at':packet[2].isoformat(timespec='milliseconds'),'elapsed_s':packet[1]-ready_mono,'image_file':name,'snapshot_file':meta,'log_file':log.name,'width':image.shape[1],'height':image.shape[0]},'readback':{'observed_at':datetime.now().astimezone().isoformat(),'synchronized_with_image':False,'stream':stream.actual,'controls':readback},'applied_roi':actual_roi,'options':{'force':args.force,'once':args.once,'interactive':args.interactive,'absolute_paths':args.absolute_paths}})
                    if csv_state is not None:
                        snapshot['session']['capture']['csv_file']=csv_state['filename']
                    pending={'attempt':shot_attempt,'name':name,'meta':meta,'wall':packet[2],'mono':packet[1],'shape':image.shape,'rotate':int(settings['transforms']['rotate'])%360}
                    worker=threading.Thread(target=save_job,args=(image,snapshot,name,meta))
                    pending['thread']=worker
                    status='SAVING'
                    worker.start()
                except (ValueError,cv2.error) as exc:
                    shot_failure('roi' if 'ROI' in str(exc) else 'acquisition',exc,name,continued=not args.once,attempt=shot_attempt)
                    status,status_until='ERROR',math.inf
                    if args.once:return 1
            if pending:
                continue
            if key in (ord('t'),ord('T')):
                text=not text
            elif key in (ord('v'),ord('V')):
                if bounds:roi_view=not roi_view
                else:roi_view=False;report.write('ROI unavailable: staying in FOV')
            elif key in (ord('f'),ord('F')) and window:
                try:window.toggle_fullscreen()
                except cv2.error as exc:preview_failed(exc)
            elif key in (ord('r'),ord('R'),ord('g'),ord('G'),ord('i'),ord('I')):
                t=settings['transforms']
                if key in (ord('r'),ord('R')):
                    t['rotate']=(t['rotate']+90)%360
                else:
                    name='grayscale' if key in (ord('g'),ord('G')) else 'inverse'
                    t[name]=not t[name]
                q.overrides.append({'setting':'transforms','source':'preview','value':deepcopy(t)})
                report.write('Transforms: '+json.dumps(t))
            elif key in (ord('+'),ord('='),ord('-'),ord('_'),ord('.'),ord('0')):
                previous=deepcopy(settings['exposure'])
                try:
                    if key==ord('0'):
                        settings['exposure']['auto']=True
                    else:
                        old=previous.get('exposure_ms',20)
                        longer=key in (ord('+'),ord('='))
                        if key==ord('.'):
                            value=20
                        elif previous.get('auto'):
                            value=25 if longer else 15
                        else:
                            candidates=[v for v in EXPOSURE_STEPS if v>old+1e-8] if longer else [v for v in EXPOSURE_STEPS if v<old-1e-8]
                            value=min(candidates) if longer and candidates else max(candidates) if candidates else old
                        settings['exposure'].update({'auto':False,'exposure_ms':value})
                    expected=apply_settings(camera,settings,report.write)
                    readback=settle(stream,expected,show,args.settle,args.settle_frames,args.settle_timeout)
                    report.write('Exposure: '+json.dumps(settings['exposure'])+'; readback '+json.dumps(readback))
                    q.overrides.append({'setting':'exposure','source':'preview','value':deepcopy(settings['exposure'])})
                except ValueError as exc:
                    settings['exposure']=previous
                    report.write('Exposure unchanged: '+str(exc))
                    status,status_until='ERROR',math.inf
    finally:
        if pending:
            # Normal exit and Ctrl+C finish in-flight writes before cleanup.
            pending['thread'].join()
            ok, saved, error = jobs.get()
            result_text = 'OK' if ok else 'ERROR: '+str(error)
            if not ok:shot_failure(saved['category'],error,pending['name'],continued=False,attempt=pending['attempt'])
            report.write(f'{number:0{still["digits"]}d}  {pending["wall"].isoformat(timespec="milliseconds")}  +{pending["mono"]-ready_mono:.3f} s  {report.path(directory/pending["name"])}  {pending["shape"][1]}x{pending["shape"][0]}  R: {int(pending.get("rotate",0))%360}°  {result_text}')
        if stream:
            stream.close()
        if window:
            try:window.close()
            except cv2.error:pass


def main(argv=None):
    args=resolve_output_level(parser().parse_args(argv))
    report=Reporter(absolute=args.absolute_paths)
    try:
        return run(args,report)
    except KeyboardInterrupt:
        report.write('Interrupted.')
        return 130
    except Exception as exc:
        report.write('ERROR: '+str(exc))
        if args.debug:
            traceback.print_exc()
        return 1
    finally:
        report.close()


if __name__=='__main__':
    raise SystemExit(main())
