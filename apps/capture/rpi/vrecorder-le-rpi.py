#!/usr/bin/env python3
"""Raspberry Pi VRECORDER Light Edition: sensor-timed lossless FFV1/MKV."""
from __future__ import annotations

import argparse
from copy import deepcopy
import importlib.util
import json
import math
import os
from pathlib import Path
import queue
import re
import shutil
import sys
import threading
import time
import traceback

HERE = Path(__file__).resolve().parent
ROOT = HERE if (HERE/'camera_shared'/'__init__.py').is_file() else HERE.parents[2]
USB = ROOT if ROOT == HERE else ROOT/'apps/capture/usb'
if str(USB) not in sys.path:
    sys.path.insert(0, str(USB))
STILL = HERE/'camera-rpi.py'
spec = importlib.util.spec_from_file_location('_rpi_video_still', STILL)
still = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = still
spec.loader.exec_module(still)

from camera_shared.iso import iso_to_analogue_gain
from camera_shared.terminal_output import add_output_arguments, configure_pi_logging, resolve_output_level
from vrecorder import video_config
from rpi_vrecorder_le.recording import Recorder, jsonable, seconds
from rpi_vrecorder_le.preview import Preview

VERSION = '1.0.1'


def positive(text):
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError('must be finite and positive')
    return value


def nonnegative(text):
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError('must be finite and nonnegative')
    return value


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    p.add_argument('--version', action='version', version='vrecorder-le-rpi.py '+VERSION)
    add_output_arguments(p)
    p.add_argument('-i', '--interactive', action='store_true', help='prompt for camera, controls and mode')
    p.add_argument('--config', type=Path, help='rpicam.json; otherwise GP/P/WD discovery')
    p.add_argument('--video-config', type=Path, help='existing LE video.json overlay')
    p.add_argument('--camera', type=still.index, help='Picamera2 camera index')
    p.add_argument('--camera-number', type=int, help='1-based detected camera entry')
    p.add_argument('--device', help='exact Picamera2 camera Id')
    p.add_argument('--list-cameras', action='store_true')
    p.add_argument('--list-modes', action='store_true')
    p.add_argument('--sensor-mode', type=still.index)
    p.add_argument('--resolution', type=still.rc._parse_resolution, help='recording WIDTHxHEIGHT')
    p.add_argument('--fps', type=positive, help='requested fixed capture FPS')
    p.add_argument('--exposure', type=positive, help='manual exposure in milliseconds')
    p.add_argument('--auto-exposure', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--ev', type=float, help='EV for automatic exposure')
    gain = p.add_mutually_exclusive_group()
    gain.add_argument('--gain', type=positive, help='analogue gain multiplier')
    gain.add_argument('--iso', '--ISO', type=positive,
                      help='Gain-based ISO scale: ISO 100 = analogue gain 1x.')
    p.add_argument('--auto-wb', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--rgain', type=positive, help='manual red ColourGain')
    p.add_argument('--bgain', type=positive, help='manual blue ColourGain')
    p.add_argument('--af-mode', choices=('auto', 'manual'), help='auto: continuous autofocus')
    focus = p.add_mutually_exclusive_group()
    focus.add_argument('--af-lock', action='store_true', help='verified one-shot AF then Manual LensPosition lock')
    focus.add_argument('--lens-position', type=nonnegative, help='manual LensPosition in dioptres')
    p.add_argument('--roi', type=Path, help='shared roi.json; otherwise GP/P/WD discovery')
    p.add_argument('--recording-mode', choices=('fov', 'roi'), help='recorded FOV or exact ROI')
    p.add_argument('--preview', choices=('on', 'off'))
    p.add_argument('--preview-view', choices=('follow', 'fov', 'roi'))
    p.add_argument('--preview-width', type=int)
    p.add_argument('--preview-fps', type=positive)
    p.add_argument('--headless', action='store_true')
    p.add_argument('--text-style', choices=('overlay', 'panel'), default='overlay')
    p.add_argument('--output', '--output-dir', type=Path, help='WD-relative recording directory')
    p.add_argument('--duration', type=positive, help='sensor-timed clip duration seconds')
    p.add_argument('--auto-record', action='store_true')
    p.add_argument('--ffmpeg', default='ffmpeg', help='FFV1 read-only verification tool')
    p.add_argument('--ffprobe', default='ffprobe', help='FFV1 packet/PTS inspection tool')
    args = resolve_output_level(p.parse_args(argv))
    if args.camera_number is not None and args.camera_number < 1:
        p.error('--camera-number must start at 1')
    if args.iso is not None:
        try: args.gain = iso_to_analogue_gain(args.iso)
        except ValueError as exc: p.error(str(exc))
    if (args.rgain is None) != (args.bgain is None):
        p.error('--rgain and --bgain must be given together')
    if args.rgain is not None and args.auto_wb is True:
        p.error('manual ColourGains conflict with --auto-wb')
    if args.exposure is not None and args.auto_exposure is True:
        p.error('--exposure conflicts with --auto-exposure')
    if args.ev is not None and (not math.isfinite(args.ev) or args.exposure is not None or args.auto_exposure is False):
        p.error('--ev requires automatic exposure and a finite value')
    manual = args.af_lock or args.lens_position is not None
    if manual and args.af_mode == 'auto':
        p.error('manual focus options conflict with --af-mode auto')
    if args.af_mode == 'manual' and not manual:
        p.error('--af-mode manual requires --af-lock or --lens-position')
    if manual: args.af_mode = 'manual'
    if args.preview_width is not None and not 64 <= args.preview_width <= 3840:
        p.error('--preview-width must be 64..3840')
    if args.preview_fps is not None and not 1 <= args.preview_fps <= 30:
        p.error('--preview-fps must be 1..30')
    return args


def interactive_controls(args, camera, modes, read=input, write=print):
    """LE's pre-open choice point; no control changes are made mid-clip."""
    write('Sensor modes:')
    for i, mode in enumerate(modes):
        write(f'{i}: {mode["size"]} {mode.get("bit_depth")} bit, up to {mode.get("fps")} fps')
    args.sensor_mode = int(read(f'Sensor mode [{args.sensor_mode if args.sensor_mode is not None else 0}]: ') or
                           (args.sensor_mode if args.sensor_mode is not None else 0))
    if not 0 <= args.sensor_mode < len(modes):
        raise ValueError('sensor mode outside advertised list')
    default_resolution = args.resolution or tuple(modes[args.sensor_mode]['size'])
    args.resolution = still.rc._parse_resolution(read(f'Recording WIDTHxHEIGHT [{default_resolution[0]}x{default_resolution[1]}]: ') or
                                                   f'{default_resolution[0]}x{default_resolution[1]}')
    args.fps = positive(read(f'Capture FPS [{args.fps or 10:g}]: ') or str(args.fps or 10))
    ae = read(f'Exposure auto/manual [{"manual" if args.exposure is not None else "auto"}]: ').strip().lower()
    if ae not in ('', 'auto', 'manual'):
        raise ValueError('exposure must be auto or manual')
    if ae == 'manual' or (not ae and args.exposure is not None):
        args.exposure = positive(read(f'Exposure ms [{args.exposure or 8:g}]: ') or str(args.exposure or 8))
        args.auto_exposure = False
    else:
        args.exposure, args.auto_exposure = None, True
        value = read(f'EV [{args.ev or 0:g}]: ').strip()
        if value: args.ev = float(value)
    gain = read(f'Analogue gain multiplier or ISO N [{"ISO "+str(args.iso) if args.iso else args.gain or "auto"}]: ').strip()
    if gain:
        if gain.lower().startswith('iso '):
            args.iso = positive(gain[4:].strip()); args.gain = iso_to_analogue_gain(args.iso)
        elif gain.lower() == 'auto':
            args.iso = args.gain = None
        else:
            args.gain = positive(gain); args.iso = None
    wb = read(f'White balance auto/manual [{"manual" if args.rgain is not None else "auto"}]: ').strip().lower()
    if wb not in ('', 'auto', 'manual'):
        raise ValueError('white balance must be auto or manual')
    if wb == 'manual' or (not wb and args.rgain is not None):
        args.rgain = positive(read(f'Rgain [{args.rgain or 1:g}]: ') or str(args.rgain or 1))
        args.bgain = positive(read(f'Bgain [{args.bgain or 1:g}]: ') or str(args.bgain or 1))
        args.auto_wb = False
    else:
        args.rgain = args.bgain = None; args.auto_wb = True
    if 'AfMode' in camera.get('controls', {}):
        focus = read(f'Focus auto/lock/manual [{"lock" if args.af_lock else "manual" if args.lens_position is not None else "auto"}]: ').strip().lower()
        if focus not in ('', 'auto', 'lock', 'manual'):
            raise ValueError('focus must be auto, lock or manual')
        if focus == 'lock':
            args.af_lock, args.lens_position, args.af_mode = True, None, 'manual'
        elif focus == 'manual':
            args.lens_position = nonnegative(read(f'LensPosition dioptres [{args.lens_position or 1:g}]: ') or str(args.lens_position or 1))
            args.af_lock, args.af_mode = False, 'manual'
        elif focus == 'auto':
            args.af_lock, args.lens_position, args.af_mode = False, None, 'auto'
    return args


def still_arguments(args):
    other = still.parse_args([])
    for name in ('camera', 'device', 'config', 'sensor_mode', 'resolution', 'fps',
                 'exposure', 'auto_exposure', 'gain', 'iso', 'auto_wb', 'rgain', 'bgain',
                 'af_mode', 'af_lock', 'lens_position', 'roi'):
        setattr(other, name, getattr(args, name))
    other.camera_number = args.camera_number
    other.fov = True  # LE uses RecordingSpatial for one exact shared ROI.
    other.interactive = False
    return other


def choose_output(args, video):
    recording, preview = video.get('recording', {}), video.get('preview', {})
    if recording.get('recordings', 1) != 1 or video.get('motion', {}).get('resources'):
        raise ValueError('Repeated automatic recordings and motion programs are outside LE')
    if video.get('camera'):
        raise ValueError('video.json camera settings/selectors are USB-specific; use rpicam.json for RPi controls')
    duration = seconds(args.duration if args.duration is not None else recording.get('duration_s'))
    output = Path(args.output or video.get('output', {}).get('directory') or Path.cwd()/'recordings')
    if not output.is_absolute(): output = Path.cwd()/output
    view = args.recording_mode or recording.get('view', 'fov')
    roi = args.roi or recording.get('roi')
    shown = args.preview != 'off' if args.preview is not None else preview.get('enabled', True)
    width = args.preview_width if args.preview_width is not None else preview.get('width', 640)
    rate = args.preview_fps if args.preview_fps is not None else preview.get('fps', 10)
    preview_view = args.preview_view or preview.get('view', 'fov')
    if not 64 <= width <= 3840 or not 1 <= rate <= 30:
        raise ValueError('preview width/fps outside supported bounds')
    return dict(duration=duration, output=output.resolve(), view=view, roi=roi,
                preview=shown, preview_width=width, preview_fps=rate,
                preview_view=preview_view,
                auto_record=args.auto_record or recording.get('auto_record', False))


def next_stem(output):
    existing = []
    if output.is_dir():
        for path in output.iterdir():
            match = re.match(r'\.?record(\d+)(?:\.|$)', path.name)
            if match: existing.append(int(match[1]))
    return f'record{max(existing, default=0)+1:04d}'


def command(recorder, preview, line, duration):
    words = line.strip().split()
    if not words: return False
    action = words[0].lower()
    if action == 'start' and (len(words) == 1 or (len(words) == 3 and words[1] == 'duration')):
        recorder.start(next_stem(recorder.output), words[2] if len(words) == 3 else duration)
        print('Preparing source; recording queued after measured readiness.', flush=True)
    elif action == 'stop' and len(words) == 1:
        recorder.stop()
        print('Recording stopped and finalized.', flush=True)
    elif action == 'status' and len(words) == 1:
        print(json.dumps(dict(recorder.status(), preview=preview.status()), default=str, indent=2), flush=True)
    elif action == 'preview' and len(words) == 2 and words[1] in ('on', 'off'):
        preview.set_enabled(words[1] == 'on'); print(json.dumps(preview.status()), flush=True)
    elif action == 'preview' and len(words) == 2 and words[1] == 'status':
        print(json.dumps(preview.status()), flush=True)
    elif action == 'preview' and len(words) == 3 and words[1] in ('width', 'fps'):
        value = int(words[2]) if words[1] == 'width' else positive(words[2])
        if words[1] == 'width':
            if not 64 <= value <= 3840: raise ValueError('preview width must be 64..3840')
            preview.width = value; preview.aspect = None; preview._refresh()
        else:
            if not 1 <= value <= 30: raise ValueError('preview fps must be 1..30')
            preview.fps = value
        print(json.dumps(preview.status()), flush=True)
    elif action == 'recording' and len(words) == 2:
        print(json.dumps(recorder.set_recording_mode(words[1]), default=str), flush=True)
    elif action == 'roi' and len(words) == 2 and words[1] == 'show':
        print(json.dumps(recorder.spatial.summary(), default=str), flush=True)
    elif action == 'roi' and len(words) >= 3 and words[1] == 'load':
        path = line.strip().split(None, 2)[2].strip('"\'')
        print(json.dumps(recorder.load_roi(path), default=str), flush=True)
        preview.bounds = recorder.spatial.summary()['crop_bounds']
    elif action in ('close', 'exit', 'quit') and len(words) == 1:
        if recorder.state in ('STARTING', 'READY_NEXT_FRAME', 'RECORDING'):
            recorder.stop(reason='close')
        return True
    else:
        raise ValueError('Use start [duration SECONDS], stop, status, preview on/off/status/width/fps, recording fov/roi, roi show/load FILE, close')
    return False


def run(args, *, cameras=None, factory=None, preview_factory=Preview):
    configure_pi_logging(args.debug)
    cameras = still.rc.camera_rpi.discover_cameras(index=args.camera, device=args.device) if cameras is None else cameras
    if args.list_cameras:
        still.rc._print_cameras(cameras); return 0
    if (args.interactive and len(cameras) > 1 and args.camera is None
            and args.camera_number is None and args.device is None):
        for i, entry in enumerate(cameras, 1): print(f'{i}: {entry["name"]} index={entry["num"]}')
        args.camera_number = int(input('Camera list entry: '))
    camera = still.rc._select_camera(cameras, index=args.camera, device=args.device,
                                     camera_number=args.camera_number)
    if not shutil.which(args.ffmpeg) or not shutil.which(args.ffprobe):
        raise ValueError('FFmpeg and FFprobe are required for lossless recording verification')
    import av
    if 'bgr0' not in {fmt.name for fmt in av.Codec('ffv1', 'w').video_formats}:
        raise ValueError('Installed FFV1 encoder does not support lossless bgr0')
    cap = None; recorder = None; preview = None; reader = None
    reader_stop = threading.Event(); frames = queue.Queue(maxsize=2)
    try:
        cap = still.rc.PicameraCapture(camera, factory=factory)
        if args.list_modes:
            for i, mode in enumerate(cap.modes): print(i, json.dumps(jsonable(mode)))
            return 0
        if args.interactive:
            camera['controls'] = cap.picam.camera_controls
            interactive_controls(args, camera, cap.modes)
            camera.pop('controls', None)
        video, video_sources, _ = video_config.load(cwd=Path.cwd(), explicit=args.video_config)
        options = choose_output(args, video)
        if args.fps is None:
            args.fps = video.get('recording', {}).get('fps')
        settings_config = still.settings_for(still_arguments(args), camera, cap.modes)
        settings = settings_config['settings']
        if args.fps is None:
            args.fps = settings.get('stream', {}).get('fps')
        if args.fps is None:
            raise ValueError('LE requires an explicit --fps or configured recording FPS')
        args.fps = positive(str(args.fps))
        if args.resolution is None and not settings.get('resolution'):
            raise ValueError('LE requires an explicit capture resolution')
        if args.ev is not None:
            if settings['exposure'].get('auto') is not True:
                raise ValueError('--ev requires automatic exposure')
            controls = cap.picam.camera_controls
            if 'ExposureValue' not in controls or not controls['ExposureValue'][0] <= args.ev <= controls['ExposureValue'][1]:
                raise ValueError('EV outside advertised ExposureValue limits')
            settings['exposure']['ev'] = args.ev
        mode, resolution = settings_config['mode'], settings_config['resolution']
        if args.fps > mode['fps']:
            raise ValueError('Requested FPS exceeds selected sensor mode')
        period_us = round(1_000_000 / args.fps)
        manual_ms = settings['exposure'].get('exposure_ms') if settings['exposure'].get('auto') is False else None
        if manual_ms is not None and manual_ms * 1000 > period_us:
            raise ValueError('Manual exposure must not exceed requested frame period')
        cap.configure(mode, resolution, settings, af_mode=args.af_mode,
                      af_lock=args.af_lock, lens_position=args.lens_position)
        low, high = cap.frame_limits
        if not low <= period_us <= high:
            raise ValueError(f'FPS requires frame duration {period_us} us outside [{low}, {high}]')
        cap.picam.set_controls({'FrameDurationLimits': (period_us, period_us)})
        cap._changed()
        cap.actual_configuration = jsonable(cap.picam.camera_configuration())
        cap.start()
        _, first = cap.read(record_preview=False)
        def check_frame_duration(metadata):
            reported = metadata.get('FrameDuration')
            if (not isinstance(reported, (int, float)) or not math.isfinite(reported) or
                    abs(reported - period_us) > max(50, period_us * .01)):
                raise ValueError(f'FrameDuration readback {reported!r} differs from requested {period_us} us')
        check_frame_duration(cap.metadata)
        sources = [r['path'] for r in settings_config['sources'] + video_sources]
        recorder = Recorder(cap, camera, mode, resolution, args.fps, options['output'],
                            roi_file=options['roi'], recording_mode=options['view'],
                            requested_iso=args.iso, ffmpeg=args.ffmpeg, ffprobe=args.ffprobe,
                            config_sources=sources)
        bounds = recorder.spatial.summary()['crop_bounds']
        view = options['preview_view']
        if view == 'follow': view = options['view']
        preview = preview_factory(still, settings, resolution, bounds,
                                  enabled=options['preview'], width=options['preview_width'],
                                  fps=options['preview_fps'], view=view,
                                  text_style=args.text_style, headless=args.headless)
        print(f'VRECORDER LE RPi {VERSION} | {camera["name"]}, {resolution[0]}x{resolution[1]} RGB888 @ {args.fps:g} fps', flush=True)
        if args.verbose:
            print('Config sources:', ', '.join(sources) or 'defaults/CLI')
            print('Sensor mode:', json.dumps(jsonable(mode)))
            print('Stream configuration:', json.dumps(cap.actual_configuration, default=str))
            print('Requested controls:', json.dumps(cap.requested_controls(), default=str))
        if args.debug:
            print('Startup request metadata:', json.dumps(cap.metadata, default=str))
        print('Recording: FFV1 v3/MKV, bgr0 lossless; PTS from SensorTimestamp.', flush=True)
        print('Commands: start [duration SECONDS], stop, status, preview on/off/status/width/fps, recording fov/roi, roi show/load FILE, close.', flush=True)
        print('Preview: V/Space ROI/FOV, F fullscreen, T text, Q/Esc close preview only.', flush=True)

        def read_frames():
            while not reader_stop.is_set():
                try:
                    _, pixels = cap.read(record_preview=False)
                    check_frame_duration(cap.metadata)
                    item = (pixels, deepcopy(cap.metadata), cap._snapshot(), time.monotonic_ns())
                    try: frames.put(item, timeout=.05)
                    except queue.Full:
                        if recorder and recorder.state in ('STARTING', 'READY_NEXT_FRAME', 'RECORDING'):
                            recorder.app_drop_count += 1
                except Exception as exc:
                    if not reader_stop.is_set():
                        recorder.capture_health.fail(exc)
                    break
        reader = threading.Thread(target=read_frames, name='rpi-le-camera-reader', daemon=True)
        reader.start()
        commands = queue.Queue(maxsize=16)
        def read_commands():
            for line in sys.stdin:
                commands.put(line)
            commands.put(None)
        threading.Thread(target=read_commands, name='rpi-le-terminal', daemon=True).start()
        auto = options['auto_record']
        if auto:
            command(recorder, preview, 'start', options['duration'])
        last_frame_at = time.monotonic()
        while True:
            preview.poll()
            recorder.capture_health.check()
            try:
                line = commands.get_nowait()
            except queue.Empty:
                line = ...
            if line is None and not (auto and recorder.state in ('STARTING', 'READY_NEXT_FRAME', 'RECORDING')):
                break
            if line not in (..., None):
                try:
                    if command(recorder, preview, line, options['duration']): break
                except (ValueError, RuntimeError, FileExistsError) as exc:
                    if recorder.state == 'FAILED':
                        raise
                    print('Rejected: '+str(exc), file=sys.stderr, flush=True)
            try:
                pixels, metadata, snapshot, received_ns = frames.get(timeout=.02)
            except queue.Empty:
                if time.monotonic() - last_frame_at > max(5, 4/args.fps):
                    raise TimeoutError('Picamera2 stopped delivering fresh frames')
                continue
            last_frame_at = time.monotonic()
            preview.show(pixels, 'RECORDING' if recorder.state == 'RECORDING' else recorder.state)
            recorder.consume(pixels, metadata, snapshot, received_ns)
            if auto and recorder.state == 'COMPLETED_WITH_INTEGRITY_WARNINGS':
                break
        if recorder.state in ('STARTING', 'READY_NEXT_FRAME', 'RECORDING'):
            recorder.stop(reason='user-stop')
        return 0 if recorder.state != 'FAILED' else 1
    except KeyboardInterrupt:
        if recorder and recorder.state == 'FAILED':
            raise
        if recorder and recorder.state in ('STARTING', 'READY_NEXT_FRAME', 'RECORDING'):
            recorder.stop(reason='keyboard-interrupt')
        return 0
    except BaseException as exc:
        if recorder is not None:
            recorder.fail(exc)
        raise
    finally:
        original_error = sys.exc_info()[1]
        cleanup_errors = []

        def cleanup(action, *args, **kwargs):
            try:
                action(*args, **kwargs)
            except Exception as exc:
                cleanup_errors.append(exc)
                print(f'Resource cleanup failed: {exc}', file=sys.stderr)

        reader_stop.set()
        if cap is not None:
            cleanup(cap.picam.cancel_all_and_flush)
        if reader is not None:
            cleanup(reader.join, timeout=5)
            if reader.is_alive():
                print('WARNING: camera reader did not exit within 5 seconds', file=sys.stderr)
        if recorder is not None:
            cleanup(recorder.close)
        if preview is not None:
            if args.verbose:
                cleanup(lambda: print('Preview diagnostics:', json.dumps(preview.status()), flush=True))
            cleanup(preview.close)
        if cap is not None:
            cleanup(cap.release)
        if cleanup_errors and original_error is None:
            raise cleanup_errors[0]


def main(argv=None):
    args = parse_args(argv)
    try:
        return run(args)
    except Exception as exc:
        print('VRECORDER LE RPi failed: '+str(exc), file=sys.stderr, flush=True)
        if args.debug:
            traceback.print_exc()
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
