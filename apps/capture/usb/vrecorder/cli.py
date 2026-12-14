"""Minimal Linux USB single-segment command line application."""
import argparse
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import select
import shutil
import signal
import sys
import threading
import traceback

from camera_shared import camera_common as common
from camera_shared.backends.usb import camera_usb as usb
from camera_shared.backends.usb.controls import CameraControls
from camera_shared.terminal_output import add_output_arguments, resolve_output_level
from capture_common.clock import SessionClock
from capture_common.files import atomic_bytes, json_bytes
from capture_common.logfile import Reporter
from capture_common.values import number
from . import __version__
from .config import load_settings, prepare_controls, select_camera, select_mode, verify_live
from .runtime import command, extract_pts, record


def parser():
    p = argparse.ArgumentParser(description='Single fixed-FPS Linux/V4L2 recording (FFV1/MKV, full frame).')
    p.add_argument('--version', action='version', version=__version__)
    add_output_arguments(p)
    p.add_argument('-i', '--interactive', action='store_true', help='select camera and exact advertised mode')
    p.add_argument('--device')
    p.add_argument('--camera-key', help='VID:PID')
    p.add_argument('--serial')
    p.add_argument('--config', help='explicit usbcam JSON; otherwise inherit baseline files')
    p.add_argument('--width', type=int)
    p.add_argument('--height', type=int)
    p.add_argument('--fourcc', type=str.upper)
    p.add_argument('--fps', type=float)
    group = p.add_mutually_exclusive_group()
    group.add_argument('-e', '--exposure', type=float, help='manual exposure in ms (strict frame-period check)')
    group.add_argument('--auto-exposure', action='store_true')
    p.add_argument('-g', '--gain', type=int, help='native camera integer gain')
    group = p.add_mutually_exclusive_group()
    group.add_argument('-c', '--ct', type=int, help='manual WB color temperature in K')
    group.add_argument('--auto-wb', action='store_true')
    p.add_argument('-t', '--duration', type=float, help='video duration in seconds; omit for user stop')
    p.add_argument('-o', '--output', help='MKV path; default: vrecorder-YYYYMMDD-HHMMSS.mkv in WD')
    p.add_argument('--absolute-paths', action='store_true', help='show full paths in log and metadata')
    return p


def output_paths(value):
    path = Path(value).expanduser().absolute()
    if path.suffix.lower() != '.mkv':
        raise ValueError('This milestone supports only .mkv output')
    paths = {ext: path.with_suffix('.' + ext) for ext in ('mkv', 'pts', 'json', 'log')}
    if not path.parent.is_dir():
        raise ValueError('Output directory must already exist')
    for target in paths.values():
        if target.exists():
            raise FileExistsError(f'Output already exists: {target}')
    return paths


def keyboard(stop, done):
    # Canonical terminal input: no terminal-state changes or background stdin
    # threads surviving the application. EOF of a pipe does not stop capture.
    if not sys.stdin.isatty():
        return
    while not done.is_set():
        ready, _, _ = select.select([sys.stdin], [], [], .1)
        if ready:
            line = sys.stdin.readline()
            if not line:
                return
            if line.strip().lower() in ('', 'q', 'stop'):
                stop.set()
                return


def main(argv=None):
    args = resolve_output_level(parser().parse_args(argv))
    report = Reporter(absolute=args.absolute_paths)
    guard = threading.Lock()
    def log(text):
        with guard:
            report.write(text)
    paths = metadata = None
    owned_json = False
    stop, done = threading.Event(), threading.Event()
    old_signals = {}
    input_thread = None
    exit_code = 1
    try:
        if not sys.platform.startswith('linux'):
            raise ValueError(f'vrecorder-usb {__version__} supports Linux/V4L2 only; shared Windows code is unchanged')
        for exe in ('ffmpeg', 'ffprobe', 'v4l2-ctl'):
            if shutil.which(exe) is None:
                raise ValueError(f'Required executable not found: {exe}')
        duration = None if args.duration is None else number(args.duration, 'Duration (s)', positive=True)
        camera = select_camera(usb.discover_cameras(), device=args.device, key=args.camera_key,
                               serial=args.serial, interactive=args.interactive, write=log)
        settings, sources = load_settings(camera, args)
        if args.verbose:
            log('Config sources: ' + (', '.join(map(str, sources)) or 'shared defaults + CLI'))
            log('Resolved settings: ' + str(settings))
        if args.debug:
            log('Backend: Linux V4L2/FFmpeg')
        mode = select_mode(usb.get_modes(camera), settings, interactive=args.interactive, write=log)
        adapter = CameraControls(camera, None, True, fixed_fps=True)
        pairs = prepare_controls(adapter, settings, mode[3])
        # Only implemented output semantics are materialized. Do not silently
        # carry inherited still ROI/transforms into a reusable recording config.
        if settings.get('roi') or settings.get('use_roi'):
            log(f'ROI is not applied in {__version__}: recording full frame.')
        if any(settings.get('transforms', {}).values()) or settings.get('geometry'):
            log(f'Inherited image geometry/transforms are not applied in {__version__}.')
        recording_settings = {key: deepcopy(settings[key]) for key in
                              ('name', 'resolution', 'stream', 'exposure', 'white_balance') if key in settings}
        paths = output_paths(args.output or datetime.now().strftime('vrecorder-%Y%m%d-%H%M%S.mkv'))
        clock = SessionClock()
        started = clock.sample()
        shown = {ext: report.path(path) for ext, path in paths.items()}
        cfg = common.create_config('usb', defaults={}, cameras={camera['key']: recording_settings})
        metadata = {'schema_version': '1.0', 'program': 'vrecorder-usb.py', 'version': __version__,
                    'camera': {k: report.path(camera[k]) if k in ('device', 'by_id') and camera.get(k)
                               else camera.get(k) for k in ('key', 'name', 'serial', 'device', 'by_id')},
                    'camera_config': cfg, 'config_sources': [report.path(p) for p in sources],
                    'capture': {'owner': 'ffmpeg-v4l2', 'segments': 1, 'fixed_mode': list(mode),
                                'full_frame': True, 'codec': 'ffv1', 'container': 'matroska',
                                'duration_s': duration, 'resampling': False},
                    'session': {'status': 'starting', 'started_epoch_s': started.timestamp,
                                'started_iso': started.ts_iso}, 'outputs': shown,
                    'control_readback_semantics': 'V4L2 control settings; auto exposure readback is not an instantaneous measured exposure.',
                    'timestamp_semantics': 'Finalized FFV1 packet PTS relative to first video packet, milliseconds; not exposure start.'}
        atomic_bytes(paths['json'], json_bytes(metadata))
        owned_json = True
        report.attach(paths['log'])
        atomic_bytes(paths['pts'], b'# timecode format v2\n')
        log(f'vrecorder-usb.py {__version__}: {mode[0]} x {mode[1]}, {mode[2]}, {mode[3]:g} fps')
        log('Video: ' + str(paths['mkv']))
        metadata['controls_start'] = adapter.apply(recording_settings)
        metadata['control_diagnostics'] = adapter.diagnostics()
        metadata['requested_controls'] = dict(pairs)
        for notice in adapter.notices():
            log(notice)
        if recording_settings['exposure'].get('auto'):
            log('Auto exposure: raw readback is a control setting, not a measured instantaneous exposure.')
        metadata['session']['status'] = 'recording'
        argv = command(camera, mode, paths['mkv'], duration)
        metadata['command'] = [report.path(arg) if Path(arg).is_absolute() else arg for arg in argv]
        atomic_bytes(paths['json'], json_bytes(metadata), replace=True)
        def on_signal(signum, frame):
            stop.set()
        for signum in (signal.SIGINT, signal.SIGTERM):
            old_signals[signum] = signal.signal(signum, on_signal)
        input_thread = threading.Thread(target=keyboard, args=(stop, done), daemon=True)
        input_thread.start()
        log('Starting FFmpeg. Enter/Q + Enter or Ctrl+C requests safe finalization.')
        result = record(argv, log, lambda: verify_live(camera, mode, pairs), stop)
        if duration is not None and result['stop_reason'] == 'completed':
            result['stop_reason'] = 'duration'
        metadata['recording_result'] = result
        metadata['session']['status'] = 'finalizing'
        interim = deepcopy(metadata)
        if result['error']:
            interim['recording_result']['error'] = report.clean(result['error'])
        atomic_bytes(paths['json'], json_bytes(interim), replace=True)
        if paths['mkv'].exists():
            try:
                metadata['pts'] = extract_pts(paths['mkv'], paths['pts'])
                if metadata['pts']['frames'] != result['reported_frames']:
                    result['error'] = result['error'] or 'Recorded packet count differs from FFmpeg frame count'
                log(f"Finalized: {metadata['pts']['frames']} frames; PTS: {paths['pts']}")
            except Exception as exc:
                result['error'] = result['error'] or f'PTS extraction failed: {exc}'
        else:
            result['error'] = result['error'] or 'No video output'
        try:
            metadata['controls_end'] = adapter.readback()
        except Exception as exc:
            metadata['controls_end_error'] = report.clean(exc)
        metadata['session']['status'] = 'failed' if result['error'] else 'completed'
        if result['error']:
            log('ERROR: ' + result['error'])
            result['error'] = report.clean(result['error'])
        exit_code = 1 if result['error'] else 0
    except (Exception, KeyboardInterrupt) as exc:
        message = report.clean(exc) if not isinstance(exc, KeyboardInterrupt) else 'Interrupted before recording started'
        log('ERROR: ' + (str(exc) if not isinstance(exc, KeyboardInterrupt) else message))
        if args.debug and not isinstance(exc, KeyboardInterrupt):
            traceback.print_exc()
        if metadata is not None:
            metadata['session'].update(status='failed', error=message)
        exit_code = 1
    finally:
        done.set()
        if input_thread:
            input_thread.join(timeout=.3)
        for signum, handler in old_signals.items():
            signal.signal(signum, handler)
        if owned_json:
            ended = clock.sample()
            metadata['session'].update(ended_epoch_s=ended.timestamp, ended_iso=ended.ts_iso,
                                       elapsed_s=ended.elapsed_s)
            try:
                atomic_bytes(paths['json'], json_bytes(metadata), replace=True)
            except Exception as exc:
                log('ERROR saving final metadata: ' + str(exc))
                exit_code = 1
        report.close()
    return exit_code
