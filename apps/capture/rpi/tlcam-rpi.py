#!/usr/bin/env python3
"""Raspberry Pi timelapse with the USB tlcam absolute timing grid."""
from __future__ import annotations

import argparse
from copy import deepcopy
from datetime import datetime
import json
import math
import os
from pathlib import Path
import select
import signal
import sys
import threading
import time
import traceback

HERE = Path(__file__).resolve().parent
HELPERS = HERE / 'rpi_timelapse'
if str(HELPERS) not in sys.path:
    sys.path.insert(0, str(HELPERS))
os.environ.setdefault('NO_AT_BRIDGE', '1')

from deps import (still, Scheduler, CaptureWindow, estimate_capture_budget,
                  SessionClock, CycleTiming, get_sec_fractions,
                  iso_to_analogue_gain)
from preview import TimelapsePreview
from storage import SessionStore, preflight
from motion import MotionObserver
from camera_shared.config_discovery import discover
from camera_shared.terminal_output import add_output_arguments, configure_pi_logging, resolve_output_level
from capture_common.files import read_json
from tlcam.schedule import load_csv, validate as validate_schedule

VERSION = '1.0.3'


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


def number(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError('must be nonnegative')
    return value


def parser():
    p = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    add_output_arguments(p)
    p.add_argument('--quiet', action='store_true', help='omit per-image terminal rows')
    p.add_argument('--version', action='version', version='tlcam-rpi.py ' + VERSION)
    p.add_argument('-i', '--interactive', action='store_true', help='prompt for camera and timelapse settings')
    p.add_argument('-a', '--auto-start', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('-I', '--interval', type=positive, help='absolute-grid interval in seconds')
    p.add_argument('-d', '--duration', type=positive, help='session duration in seconds')
    p.add_argument('-n', '--max-frames', type=positive, help='maximum successfully saved frames')
    p.add_argument('--tlconfig', '-t', type=Path, help='timelapse overlay; otherwise discover tlcam-rpi.json from GP/P/WD')
    p.add_argument('-s', '--schedule', type=Path, help='existing tlcam CSV interval/motion schedule')
    p.add_argument('-m', '--motion', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--motion-interval', type=positive, help='capture interval during motion burst, seconds')
    p.add_argument('--motion-hold', type=nonnegative, help='hold burst after last detection, seconds')
    p.add_argument('--motion-return', choices=('previous', 'none'))
    p.add_argument('--detect-interval', type=positive, help='seconds between detector observations')
    p.add_argument('--detect-mode', choices=('motion', 'change'))
    p.add_argument('--detect-channel', choices=('gray', 'r', 'g', 'b', 'rgb'))
    p.add_argument('--detect-metric', choices=('pixels', 'mean'))
    p.add_argument('--detect-size', choices=('auto', 'original'))
    p.add_argument('--detect-threshold', type=positive, help='pixel-difference threshold')
    p.add_argument('--detect-area-percent', type=positive)
    p.add_argument('--detect-mean-threshold', type=positive)
    p.add_argument('--detect-direction', choices=('increase', 'decrease', 'either'))
    p.add_argument('--detect-denoise', choices=('median', 'off'))
    p.add_argument('--detect-kernel', type=int)
    p.add_argument('--config', type=Path, help='explicit rpicam.json camera configuration')
    p.add_argument('--camera', type=number, help='Picamera2 camera index')
    p.add_argument('--camera-number', type=positive, help='1-based detected camera entry')
    p.add_argument('--device', help='exact Picamera2 camera Id')
    p.add_argument('--list-cameras', action='store_true')
    p.add_argument('--list-modes', action='store_true')
    p.add_argument('--sensor-mode', type=number)
    p.add_argument('--resolution', type=still.rc._parse_resolution, help='saved WIDTHxHEIGHT')
    p.add_argument('--fps', type=positive, help='requested source frame rate')
    p.add_argument('-e', '--exposure', type=positive, help='manual exposure in milliseconds')
    p.add_argument('--auto-exposure', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--ev', type=float, help='exposure compensation for AE')
    gain = p.add_mutually_exclusive_group()
    gain.add_argument('-g', '--gain', type=positive, help='analogue multiplier')
    gain.add_argument('--iso', '--ISO', type=positive,
                      help='Gain-based ISO scale: ISO 100 = analogue gain 1x.')
    p.add_argument('--auto-wb', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--rgain', type=positive, help='manual red ColourGain')
    p.add_argument('--bgain', type=positive, help='manual blue ColourGain')
    p.add_argument('--af-mode', choices=('auto', 'manual'), help='auto is continuous AF')
    focus = p.add_mutually_exclusive_group()
    focus.add_argument('--af-lock', action='store_true', help='verified one-shot AF then Manual LensPosition lock')
    focus.add_argument('--lens-position', type=nonnegative, help='manual dioptres')
    focus.add_argument('--focus-distance', type=still.rc._parse_focus_distance)
    p.add_argument('--roi', type=Path, help='explicit roi.json; otherwise working-directory discovery')
    p.add_argument('--fov', action='store_true')
    p.add_argument('--rotate', type=int, choices=(0, 90, 180, 270))
    p.add_argument('--grayscale', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--inverse', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('-p', '--preview', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--preview-width', type=int)
    p.add_argument('--preview-fps', type=positive, help='initial preview FPS limit; [ and ] adjust it in the window')
    p.add_argument('--preview-view', choices=('follow', 'roi', 'fov'))
    p.add_argument('--fullscreen', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--text', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--text-style', choices=('overlay', 'panel'),
                   help='preview text style (default: overlay)')
    p.add_argument('--output-dir', type=Path)
    p.add_argument('--datetime-dir', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--name')
    p.add_argument('--prefix')
    p.add_argument('--digits', type=int)
    p.add_argument('--start', type=number)
    p.add_argument('--format', choices=('jpg', 'png'))
    p.add_argument('--quality', type=int)
    p.add_argument('--artist', help='image author (otherwise use configured Artist or local artist.txt)')
    p.add_argument('--copyright', help='optional independent copyright notice')
    p.add_argument('--legacy-copyright', action=argparse.BooleanOptionalAction, default=None,
                   help='use Artist as Copyright when no independent notice is configured')
    p.add_argument('-f', '--force', action='store_true')
    return p


def parse_args(argv=None):
    p = parser()
    args = resolve_output_level(p.parse_args(argv))
    if args.iso is not None:
        try:
            args.gain = iso_to_analogue_gain(args.iso)
        except ValueError as exc:
            p.error(str(exc))
    if (args.rgain is None) != (args.bgain is None):
        p.error('--rgain and --bgain must be given together')
    if args.rgain is not None and args.auto_wb is True:
        p.error('manual ColourGains conflict with --auto-wb')
    if args.exposure is not None and args.auto_exposure is True:
        p.error('--exposure conflicts with --auto-exposure')
    if args.ev is not None and (not math.isfinite(args.ev) or args.auto_exposure is False or args.exposure is not None):
        p.error('--ev requires automatic exposure and a finite value')
    manual = args.af_lock or args.lens_position is not None or args.focus_distance is not None
    if manual and args.af_mode == 'auto':
        p.error('manual focus options conflict with --af-mode auto')
    if args.af_mode == 'manual' and not manual:
        p.error('--af-mode manual requires --af-lock, --lens-position or --focus-distance')
    if manual:
        args.af_mode = 'manual'
    if args.preview_width is not None and not 64 <= args.preview_width <= 3840:
        p.error('--preview-width must be 64..3840')
    if args.preview_fps is not None and not 1 <= args.preview_fps <= 30:
        p.error('--preview-fps must be 1..30')
    if args.max_frames is not None and not args.max_frames.is_integer():
        p.error('--max-frames must be an integer')
    if args.camera_number is not None and not args.camera_number.is_integer():
        p.error('--camera-number must be an integer')
    if args.roi and args.fov:
        p.error('--roi and --fov are alternatives')
    return args


def timelapse_settings(args):
    """Working-directory overlay; USB tlcam.json is deliberately not imported."""
    result = {'capture': {'interval_s': 2.0, 'duration_s': None, 'max_frames': None,
                          'auto_start_capture': False},
              'output': {'datetime_dir': True},
              'preview': {'enabled': True, 'max_fps': 2.0, 'width': None,
                          'view': 'follow', 'fullscreen': False, 'text': True,
                          'text_style': 'overlay'},
              'detection': {'enabled': False, 'disabled': False, 'mode': 'motion',
                            'channel': 'gray', 'metric': 'pixels', 'interval_s': 1.0,
                            'size': 'auto',
                            'pixels': {'threshold': 10, 'area_percent': 1.0,
                                       'denoise': {'method': 'median', 'kernel_size': 3}},
                            'mean': {'threshold': 10.0, 'direction': 'either'},
                            'motion_capture': {'interval_s': None, 'hold_s': 0.0, 'return': None}},
              'schedule': None}
    sources = discover('tlcam-rpi.json', start=Path.cwd(), explicit=args.tlconfig)
    allowed = {'capture': {'interval_s', 'duration_s', 'max_frames', 'auto_start_capture'},
               'output': {'base_dir', 'datetime_dir', 'name', 'prefix', 'digits',
                          'first_number', 'format', 'jpeg_quality', 'artist', 'copyright', 'legacy_copyright'},
               'preview': {'enabled', 'max_fps', 'width', 'view', 'fullscreen', 'text',
                           'text_style'}}
    allowed['detection'] = set(result['detection'])
    allowed['schedule'] = None
    for path in sources:
        document = read_json(path)
        if not isinstance(document, dict) or set(document) - {'schema_version', 'program', 'settings'}:
            raise ValueError(f'{path}: invalid tlcam-rpi document')
        if document.get('schema_version') != '1.0' or document.get('program') != 'tlcam-rpi.py':
            raise ValueError(f'{path}: expected tlcam-rpi.py schema 1.0')
        settings = document.get('settings')
        if not isinstance(settings, dict) or set(settings) - set(allowed):
            raise ValueError(f'{path}: unsupported settings block')
        for block, values in settings.items():
            if block == 'schedule':
                result['schedule'] = load_csv(path.parent / values) if isinstance(values, str) else values
                continue
            if not isinstance(values, dict) or set(values) - allowed[block]:
                raise ValueError(f'{path}: unsupported {block} field')
            values = dict(values)
            if block == 'output' and 'base_dir' in values:
                values['base_dir'] = str((path.parent / values['base_dir']).expanduser().resolve())
            if block == 'detection':
                result[block] = still.common.deep_merge(result[block], values)
            else:
                result[block].update(values)
    c, o, v = result['capture'], result['output'], result['preview']
    d = result['detection']
    if args.motion is not None:
        d['enabled'], d['disabled'] = args.motion, not args.motion
    motion_options = ((args.motion_interval, 'motion_capture', 'interval_s'),
                      (args.motion_hold, 'motion_capture', 'hold_s'),
                      (args.motion_return, 'motion_capture', 'return'),
                      (args.detect_threshold, 'pixels', 'threshold'),
                      (args.detect_area_percent, 'pixels', 'area_percent'),
                      (args.detect_mean_threshold, 'mean', 'threshold'),
                      (args.detect_direction, 'mean', 'direction'),
                      (args.detect_denoise, 'pixels', 'denoise'))
    for value, block, key in motion_options:
        if value is not None:
            if key == 'denoise':
                d['pixels']['denoise']['method'] = value
            else:
                d[block][key] = value
    if args.detect_kernel is not None:
        d['pixels']['denoise']['kernel_size'] = args.detect_kernel
    for key, value in (('interval_s', args.detect_interval), ('mode', args.detect_mode),
                       ('channel', args.detect_channel), ('metric', args.detect_metric),
                       ('size', args.detect_size)):
        if value is not None:
            d[key] = value
    if args.schedule is not None:
        result['schedule'] = load_csv(args.schedule)
    for key, value in (('interval_s', args.interval), ('duration_s', args.duration),
                       ('max_frames', args.max_frames), ('auto_start_capture', args.auto_start)):
        if value is not None:
            c[key] = int(value) if key == 'max_frames' else value
    for key, value in (('base_dir', args.output_dir), ('datetime_dir', args.datetime_dir),
                       ('name', args.name), ('prefix', args.prefix), ('digits', args.digits),
                       ('first_number', args.start), ('format', args.format),
                       ('jpeg_quality', args.quality), ('artist', args.artist),
                       ('copyright', args.copyright), ('legacy_copyright', args.legacy_copyright)):
        if value is not None:
            o[key] = str(Path(value).expanduser().resolve()) if key == 'base_dir' else value
    for key, value in (('enabled', args.preview), ('max_fps', args.preview_fps),
                       ('width', args.preview_width), ('view', args.preview_view),
                       ('fullscreen', args.fullscreen), ('text', args.text),
                       ('text_style', args.text_style)):
        if value is not None:
            v[key] = value
    for key in ('interval_s', 'duration_s'):
        if c[key] is not None and (not isinstance(c[key], (int, float)) or isinstance(c[key], bool)
                                   or not math.isfinite(c[key]) or c[key] <= 0):
            raise ValueError(f'{key} must be finite and positive')
    if c['interval_s'] is None:
        raise ValueError('timelapse requires a positive interval')
    if c['max_frames'] is not None and (type(c['max_frames']) is not int or c['max_frames'] < 1):
        raise ValueError('max_frames must be a positive integer')
    if type(c['auto_start_capture']) is not bool:
        raise ValueError('auto_start_capture must be boolean')
    if type(v['enabled']) is not bool or type(v['fullscreen']) is not bool or type(v['text']) is not bool:
        raise ValueError('preview flags must be boolean')
    if v['view'] not in ('follow', 'roi', 'fov'):
        raise ValueError('preview view must be follow, roi or fov')
    if v['text_style'] not in ('overlay', 'panel'):
        raise ValueError('preview text_style must be overlay or panel')
    if not isinstance(v['max_fps'], (int, float)) or not 1 <= v['max_fps'] <= 30:
        raise ValueError('preview max_fps must be 1..30')
    if v['width'] is not None and (type(v['width']) is not int or not 64 <= v['width'] <= 3840):
        raise ValueError('preview width must be 64..3840')
    if d['mode'] not in ('motion', 'change') or d['channel'] not in ('gray', 'r', 'g', 'b', 'rgb'):
        raise ValueError('invalid detector mode/channel')
    if d['metric'] not in ('pixels', 'mean') or d['size'] not in ('auto', 'original'):
        raise ValueError('invalid detector metric/size')
    if not isinstance(d['interval_s'], (int, float)) or not math.isfinite(d['interval_s']) or d['interval_s'] <= 0:
        raise ValueError('detect interval must be finite and positive')
    if not 0 < d['pixels']['threshold'] <= 255 or not 0 < d['pixels']['area_percent'] <= 100:
        raise ValueError('invalid pixel detector threshold/area')
    if d['pixels']['denoise']['method'] not in ('median', 'off') or not isinstance(d['pixels']['denoise']['kernel_size'], int) or d['pixels']['denoise']['kernel_size'] < 3 or d['pixels']['denoise']['kernel_size'] % 2 == 0:
        raise ValueError('detector kernel must be odd and at least 3')
    if d['mean']['direction'] not in ('increase', 'decrease', 'either') or d['mean']['threshold'] <= 0:
        raise ValueError('invalid mean detector settings')
    if d['motion_capture']['return'] not in (None, 'previous', 'none'):
        raise ValueError('invalid motion return policy')
    if d['enabled'] and not d['disabled'] and d['motion_capture']['interval_s'] is None:
        raise ValueError('motion capture requires --motion-interval or configured interval_s')
    if d['motion_capture']['interval_s'] is not None and d['motion_capture']['interval_s'] <= 0:
        raise ValueError('motion capture interval must be positive')
    result['schedule'] = None if result['schedule'] is None else {'events': validate_schedule(result['schedule'], c['interval_s'], motion_enabled=not d['disabled'])}
    return result, sources


def still_arguments(args, timelapse):
    other = still.parse_args([])
    for name in ('camera', 'device', 'config', 'sensor_mode', 'resolution', 'fps',
                 'exposure', 'auto_exposure', 'gain', 'iso', 'auto_wb', 'rgain', 'bgain',
                 'af_mode', 'af_lock', 'lens_position', 'focus_distance', 'roi',
                 'fov', 'rotate', 'grayscale', 'inverse', 'format', 'quality',
                 'artist', 'copyright', 'legacy_copyright', 'name', 'prefix', 'digits', 'start',
                 'force', 'interactive'):
        setattr(other, name, getattr(args, name))
    other.camera_number = int(args.camera_number) if args.camera_number is not None else None
    output = timelapse['output']
    for key, attr in (('base_dir', 'output_dir'), ('datetime_dir', 'datetime_dir'),
                      ('name', 'name'), ('prefix', 'prefix'), ('digits', 'digits'),
                      ('first_number', 'start'), ('format', 'format'),
                      ('jpeg_quality', 'quality'), ('artist', 'artist'),
                      ('copyright', 'copyright'), ('legacy_copyright', 'legacy_copyright')):
        if key in output:
            setattr(other, attr, Path(output[key]) if key == 'base_dir' else output[key])
    other.preview = timelapse['preview']['enabled']
    other.fullscreen = timelapse['preview']['fullscreen']
    other.text = timelapse['preview']['text']
    return other


def wait_absolute(deadline, stop, tick=None, *, counter=time.perf_counter):
    """Wait interruptibly for a monotonic target, servicing only an open window."""
    while not stop.is_set():
        remaining = deadline - counter()
        if remaining <= 0:
            return True
        if tick is None:
            return not stop.wait(remaining)
        sleep_for = tick(remaining)
        remaining = deadline - counter()
        if remaining > 0:
            stop.wait(min(remaining, sleep_for))
    return False


def ask_start(preview, stop):
    if not sys.stdin.isatty():
        raise ValueError('Start capture requires a terminal; use --auto-start for unattended capture')
    print('Start capture? [Y/n] (Enter in the preview also starts): ', end='', flush=True)
    while not stop.is_set():
        delay = preview.service()
        if preview.start_requested:
            print()
            return True
        # The bounded terminal wait also handles Ctrl+C after the window closes.
        readable, _, _ = select.select([sys.stdin], [], [], min(.2, delay))
        if readable:
            answer = sys.stdin.readline()
            return bool(answer) and answer.strip().lower() in ('', 'y', 'yes')
    return False


def print_image_row(row, digits, day_and_zone):
    dispatch = datetime.fromisoformat(row['ts_iso'])
    label = dispatch.strftime('%Y-%m-%d  UTC%z')
    if label != day_and_zone:
        print(f'\n{label}')
        print(f"{'Image':<{max(6, digits)}}  {'Time':>8}  {'Elapsed':>12}  {'Capture + save':>15}")
    print(f"{row['number']:0{digits}d}  ".ljust(max(6, digits) + 2)
          + f"{dispatch:%H:%M:%S}  {float(row['time']):9.1f} s  {float(row['latency_s']):12.3f} s",
          flush=True)
    return label


def run(args, *, factory=None, cameras=None, clock_factory=SessionClock,
        sync=None, fraction=get_sec_fractions, preview_factory=TimelapsePreview):
    configure_pi_logging(args.debug)
    cameras = still.rc.camera_rpi.discover_cameras(index=args.camera, device=args.device) if cameras is None else cameras
    if args.list_cameras:
        still.rc._print_cameras(cameras)
        return 0
    camera = still.rc._select_camera(cameras, index=args.camera, device=args.device,
                                      camera_number=int(args.camera_number) if args.camera_number else None)
    stop = threading.Event()
    old_signal = signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    cap = preview = store = clock = None
    machine = None
    reason = 'requested'
    exit_code = 0
    day_and_zone = None
    total_capture_save = max_capture_save = 0.0
    reported_saves = 0
    try:
        options, sources = timelapse_settings(args)
        if not options['capture']['auto_start_capture'] and not sys.stdin.isatty() and not args.list_modes:
            raise ValueError('Start capture requires a terminal; use --auto-start')
        cap = still.StillCapture(camera, factory=factory,
                                 preview_width=options['preview']['width'] or 960, fps=args.fps)
        if args.list_modes:
            for index, mode in enumerate(cap.modes):
                print(index, json.dumps(still.json_safe(mode)))
            return 0
        sa = still_arguments(args, options)
        config = still.settings_for(sa, camera, cap.modes)
        settings = config['settings']
        if args.ev is not None:
            if settings['exposure'].get('auto') is not True:
                raise ValueError('--ev requires automatic exposure')
            controls = cap.picam.camera_controls
            if 'ExposureValue' not in controls:
                raise ValueError('camera does not advertise ExposureValue')
            low, high = map(float, controls['ExposureValue'][:2])
            if not low <= args.ev <= high:
                raise ValueError(f'ExposureValue must be within [{low}, {high}]')
            settings['exposure']['ev'] = args.ev
        capture = options['capture']
        if args.interactive:
            capture['interval_s'] = positive(input(f"Interval seconds [{capture['interval_s']}]: ") or capture['interval_s'])
            limit = input(f"Maximum frames [{capture['max_frames'] or 'unlimited'}]: ").strip()
            if limit:
                capture['max_frames'] = int(positive(limit))
        output = {'base_dir': str(config['directory']),
                  'datetime_dir': config['capture']['still']['datetime_dir'],
                  'name': config['capture']['still']['name'],
                  'prefix': config['capture']['still']['prefix'],
                  'digits': config['capture']['still']['digits'],
                  'first_number': config['capture']['still']['start'],
                  'format': settings['image']['format'],
                  'jpeg_quality': settings['image']['quality'],
                  'artist': config['capture']['artist'],
                  'copyright': config['capture'].get('copyright', '')}
        preflight(config['directory'], output, args.force)
        bounds = still.roi_bounds(config['roi'])
        cap.target_fps = settings.get('stream', {}).get('fps')
        cap.configure(config['mode'], config['resolution'], settings,
                      af_mode=sa.af_mode, af_lock=sa.af_lock,
                      lens_position=sa.lens_position, focus_distance=sa.focus_distance)
        options['preview']['enabled'] = config['capture']['preview']['enabled']
        if (options['preview']['enabled'] and not os.getenv('DISPLAY') and not os.getenv('WAYLAND_DISPLAY')
                and preview_factory is TimelapsePreview):
            print('WARNING: No display session; continuing without preview.', file=sys.stderr)
            options['preview']['enabled'] = False
        preview = preview_factory(options['preview']['enabled'], settings, config['resolution'], bounds,
                                  width=options['preview']['width'], view=options['preview']['view'],
                                  fullscreen=options['preview']['fullscreen'],
                                  text_style=options['preview']['text_style'])
        preview.text = options['preview']['text']
        preview.period = 1 / options['preview']['max_fps']
        if preview.enabled:
            cap.picam.real.post_callback = preview.receive
        cap.start()  # Verify one-shot AF, when selected, before the measurement clock.
        _, first = cap.read(record_preview=False)
        print(f"Raspberry Pi Timelapse {VERSION}\n"
              f"Camera: {camera['model']} | Resolution: {config['resolution'][0]} × {config['resolution'][1]} | "
              f"Interval: {capture['interval_s']:g} s", flush=True)
        if args.verbose or args.debug:
            print('Config sources:', ', '.join(map(str, [*config['sources'], *sources])) or 'defaults/CLI')
            print('Stream configuration:', json.dumps(cap.actual_configuration, default=str))
            print('Sensor mode:', json.dumps(still.json_safe(config['mode']), default=str))
            print('Requested controls:', json.dumps(cap.requested_controls(), default=str))
        if args.debug:
            print('First request:', json.dumps(cap.metadata, default=str))
        if preview.enabled:
            preview.frames.append(first)
            preview.service()
        del first
        if not capture['auto_start_capture'] and not ask_start(preview, stop):
            return 0
        if stop.is_set():
            return 0
        interval = capture['interval_s']
        machine = Scheduler(interval, first_number=output['first_number'], digits=output['digits'],
                            duration=capture['duration_s'], max_frames=capture['max_frames'])
        detector_settings = options['detection']
        motion_capture = detector_settings['motion_capture']
        if detector_settings['enabled'] and not detector_settings['disabled']:
            machine.queue(0, 'base_motion', interval=motion_capture['interval_s'],
                          hold=motion_capture['hold_s'], return_mode=motion_capture['return'])
        if options['schedule'] is not None:
            machine.add_schedule([event for event in options['schedule']['events']
                                  if not (detector_settings['disabled'] and event['action'] == 'motion')])
        camera_budget = {'exposure': settings['exposure'],
                         'stream': {'fps': cap.target_fps or config['mode'].get('fps', 30.)}}
        machine.capture_window = CaptureWindow(estimate_capture_budget(camera_budget))
        machine.capture_window.offset(interval)  # Fail before creating files if impossible.
        if motion_capture['interval_s'] is not None and (detector_settings['enabled'] or options['schedule']):
            machine.capture_window.offset(motion_capture['interval_s'])
        session_settings = {'camera': {'selector': deepcopy(camera), 'settings': deepcopy(settings)},
                            'capture': deepcopy(capture), 'output': deepcopy(output),
                            'preview': deepcopy(options['preview']), 'roi': deepcopy(config['roi']),
                            'detection': deepcopy(detector_settings), 'schedule': deepcopy(options['schedule'])}
        provenance = [dict(path=path, role='camera') for path in config['sources']]
        provenance.extend(dict(path=path, role='timelapse') for path in sources)
        if config['roi_source'] and config['roi_source'] != 'rpicam.json embedded ROI':
            provenance.append(dict(path=config['roi_source'], role='roi'))
        if args.schedule is not None:
            provenance.append(dict(path=args.schedule, role='schedule'))
        store = SessionStore(config['directory'], output, still.json_safe(session_settings),
                             camera, cap, provenance, config['requested_iso'], force=args.force,
                             software_version=VERSION)
        store.capture_window = machine.capture_window
        print(f'Session directory: {store.directory}\nMetadata: {store.meta_path.name}', flush=True)
        print('Ctrl+C stops after the current image.', flush=True)
        if preview.enabled:
            print('Preview: [ / ] adjusts FPS, ? shows controls, Q/Esc closes the window.', flush=True)
        store.started()
        # Align the origin near the next wall-clock second, then use monotonic targets.
        if sync is None:
            alignment = (-fraction(6)) % 1
            wait_absolute(time.perf_counter() + alignment, stop, preview.service if preview.enabled else None)
        else:
            sync(fraction)
        clock = clock_factory()
        preview.status = 'LIVE'
        motion = MotionObserver(detector_settings)
        next_detect = 0.0
        last_acquisition = .1
        rule_id = None
        def flush_events():
            nonlocal next_detect
            for event in machine.events:
                store.event(event['kind'], event, str(event['time_s']), machine.cycle)
                if event['kind'] == 'drop':
                    print(f"WARNING: Missed {event['count']} capture slot(s): {event['reason']}", file=sys.stderr)
                if event['kind'] == 'reference_reset':
                    motion.reset()
                    next_detect = clock.now()
            machine.events.clear()

        def save_pair(pair):
            if pair is None:
                return
            observation, identifier = pair
            if any(event['kind'] == 'motion_trigger' and event.get('rule_id') == identifier
                   for event in machine.events):
                if machine.pauses:
                    store.event('motion_pair_suppressed', 'Automatic saving paused',
                                f'{clock.now():.9f}', machine.cycle)
                else:
                    store.detection_pair(observation, identifier)

        while not machine.stopped:
            if stop.is_set():
                machine.stopped = 'requested'
                break
            machine.advance(clock.now())
            machine.discard_expired()
            flush_events()
            current_rule = machine.motion['id'] if machine.motion is not None else None
            if current_rule != rule_id:
                motion.reset()
                next_detect = clock.now()
                rule_id = current_rule
            now = clock.now()
            target = machine.next_capture
            if machine.stopped:
                break
            capture_due = target is not None and float(target) <= now
            detect_due = machine.motion is not None and 'settle' not in machine.pauses and next_detect <= now
            exposure_s = (cap.manual_us or cap.metadata.get('ExposureTime') or 0) / 1e6
            defer_detection = (not capture_due and detect_due and target is not None and
                               float(target) - now <= max(last_acquisition, exposure_s))
            if not capture_due and not (detect_due and not defer_detection):
                wakeup = machine.next_wakeup()
                candidates = [float(wakeup)] if wakeup is not None else []
                if machine.motion is not None and 'settle' not in machine.pauses and not defer_detection:
                    candidates.append(next_detect)
                if not candidates:
                    machine.stopped = 'requested'
                    break
                deadline = clock.origin + min(candidates)
            else:
                deadline = clock.counter()
            if deadline is None:
                machine.stopped = 'requested'
                break
            if not wait_absolute(deadline, stop, preview.service if preview.enabled else None, counter=clock.counter):
                machine.stopped = 'requested'
                break
            machine.advance(clock.now())
            machine.discard_expired()
            flush_events()
            now = clock.now()
            target = machine.next_capture
            capture_due = target is not None and float(target) <= now
            detect_due = machine.motion is not None and 'settle' not in machine.pauses and next_detect <= now
            if not capture_due and not detect_due:
                continue
            preview.collecting = False
            timing = CycleTiming(clock)
            attempt = machine.begin(timing.start.elapsed_s) if capture_due else None
            reused_detection = attempt is None
            pair = None
            acquisition_start = clock.now()
            try:
                if attempt is not None:
                    full, record, received_at = cap.capture_still()
                    record['tool'] = 'tlcam-rpi.py'
                    metadata = record['frame_metadata']
                else:
                    cap.picam.stream = 'main'
                    try:
                        _, full = cap.read(record_preview=False)
                        metadata = deepcopy(cap.metadata)
                        record = cap._snapshot()
                        record['tool'] = 'tlcam-rpi.py'
                        record['requested_controls'] = deepcopy(cap.requested_controls())
                        record['stream_configuration'] = deepcopy(cap.actual_configuration)
                        record['sensor_mode'] = deepcopy(cap.sensor_mode)
                        received_at = datetime.now().astimezone().isoformat(timespec='milliseconds')
                    finally:
                        cap.picam.stream = 'lores'
                frame_received_s = clock.now()
                last_acquisition = max(.001, frame_received_s - acquisition_start)
                if detect_due:
                    pair = motion.observe(full, metadata, bounds, frame_received_s,
                                          machine, image_saved=attempt is not None, received_at=received_at)
                    next_detect = frame_received_s + detector_settings['interval_s']
                if attempt is None:
                    machine.advance(clock.now())
                    if machine.next_capture is not None and machine.next_capture <= machine.time:
                        timing = CycleTiming(clock)
                        attempt = machine.begin(timing.start.elapsed_s)
                if attempt is not None:
                    # This request owns full; encode the ROI view synchronously before releasing it.
                    pixels = still.transform_image(still.crop_image(full, bounds),
                                                   settings['transforms'], settings.get('geometry'))
                    row = store.save(attempt.number, pixels, record, received_at,
                                     frame_received_s, timing, attempt, clock,
                                     machine.effective_interval or interval,
                                     basis=('delivered_frame_selection' if reused_detection
                                            else 'application_acquisition_dispatch'))
                    del pixels
                del full
            except Exception as exc:
                if attempt is not None:
                    machine.finish(clock.now(), saved=False)
                try:
                    store.event('capture_failed' if attempt is not None else 'detection_failed',
                                {'error_type': type(exc).__name__, 'errno': getattr(exc, 'errno', None)},
                                f'{clock.now():.9f}', machine.cycle)
                except OSError as log_error:
                    print(f'ERROR: Could not record failure: {log_error}', file=sys.stderr)
                raise
            if attempt is not None:
                machine.finish(clock.now(), saved=True)
            else:
                machine.advance(clock.now())
            save_pair(pair)
            flush_events()
            # The last lores view remains mapped while the full measurement image is saved.
            if attempt is not None:
                capture_save = float(row['latency_s'])
                total_capture_save += capture_save
                max_capture_save = max(max_capture_save, capture_save)
                reported_saves += 1
                if not args.quiet:
                    day_and_zone = print_image_row(row, output['digits'], day_and_zone)
        reason = machine.stopped or 'requested'
        exit_code = 0 if reason in ('max_frames', 'duration', 'number_limit', 'requested') else 1
    except KeyboardInterrupt:
        reason = 'requested'
        exit_code = 130
    except Exception as exc:
        reason = 'runtime_error'
        print('ERROR:', exc, file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        exit_code = 1
    finally:
        signal.signal(signal.SIGINT, old_signal)
        try:
            if machine is not None and store is not None:
                if machine.attempt is not None:
                    machine.finish(clock.now() if clock is not None else machine.time, saved=False)
                try:
                    end_reason = machine.stopped if reason == 'requested' and machine.stopped else reason
                    elapsed = clock.now() if clock is not None else 0
                    store.finish(machine, end_reason, elapsed)
                except OSError as exc:
                    print(f'ERROR: Session metadata incomplete: {exc}', file=sys.stderr)
                    exit_code = 1
                print(f"\nSaved: {machine.saved} | Failed: {machine.failed} | Missed: {machine.dropped} | "
                      f"Requested limit: {capture['max_frames'] or 'unlimited'} | Elapsed: {elapsed:.1f} s",
                      flush=True)
                if reported_saves:
                    print(f"Capture + save: mean {total_capture_save / reported_saves:.3f} s, "
                          f"max {max_capture_save:.3f} s", flush=True)
                print(f"Stopped: {end_reason.replace('_', ' ')}", flush=True)
        finally:
            try:
                if store is not None:
                    try:
                        store.close()
                    except OSError as exc:
                        print(f'ERROR: Could not close session files: {exc}', file=sys.stderr)
                        exit_code = 1
            finally:
                try:
                    if preview is not None:
                        if args.debug:
                            print('Preview diagnostics:', json.dumps(preview.diagnostics(), default=str), flush=True)
                        preview.close()
                finally:
                    if cap is not None:
                        cap.release()
                        # Remove the hook after stopping the camera callback thread.
                        if preview is not None:
                            cap.picam.real.post_callback = None
    return exit_code


def main(argv=None):
    return run(parse_args(argv))


if __name__ == '__main__':
    raise SystemExit(main())
