#!/usr/bin/env python3
"""Camera RPi: still-camera workflow with Picamera2 requests."""
from __future__ import annotations
import argparse
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime
from functools import lru_cache
import json
import math
import os
from pathlib import Path
import sys
import threading
import time
import traceback

# Also supports importlib-based loading from outside this directory.
HERE = Path(__file__).resolve().parent
HELPERS = HERE/'rpi_still' if (HERE/'rpi_still'/'rpi_still_deps.py').is_file() else HERE
if str(HELPERS) not in sys.path:
    sys.path.insert(0, str(HELPERS))
import cv2
from rpi_still_deps import common, defaults, roi, roi_camera as rc
from rpi_still_deps import PreviewWindow, Reporter, crop_image, transform_image
from rpi_still_backend import StillCapture
import rpi_still_storage as storage
from camera_shared.camera_preview import shortcut_panel
from camera_shared.iso import iso_to_analogue_gain
from camera_shared.dataset_metadata import portable_config_sources, portable_request_metadata, portable_roi
from camera_shared.image_metadata import capture_metadata, resolve_attribution
from camera_shared.terminal_output import add_output_arguments, configure_pi_logging, resolve_output_level

VERSION = '1.1.3'


def positive(value):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError('must be finite and positive')
    return value


def nonnegative(value):
    value = float(value)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError('must be finite and nonnegative')
    return value


def index(value):
    result = int(value)
    if result < 0:
        raise argparse.ArgumentTypeError('must be nonnegative')
    return result


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--version', action='version', version='Camera RPi '+VERSION)
    p.add_argument('-i', '--interactive', action='store_true', help='prompt for session and camera settings in the terminal')
    p.add_argument('-o', '--output-dir', type=Path)
    p.add_argument('-d', '--datetime-dir', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('-N', '--name')
    p.add_argument('--prefix')
    p.add_argument('--digits', type=int, choices=range(1, 7))
    p.add_argument('--start', type=index)
    p.add_argument('-f', '--force', action='store_true', help='archive replaced outputs before publishing replacements')
    p.add_argument('--once', action='store_true', help='one still, no GUI or prompts')
    p.add_argument('--absolute-paths', action='store_true')
    add_output_arguments(p)
    p.add_argument('--config', type=Path)
    p.add_argument('--camera', type=index, help='Picamera2 camera index, not a sensor-model assumption')
    p.add_argument('-n', '--camera-number', type=int, help='1-based entry in detected camera list')
    p.add_argument('--device', help='Picamera2 camera Id')
    p.add_argument('--list-cameras', action='store_true')
    p.add_argument('--list-modes', action='store_true')
    p.add_argument('--sensor-mode', type=index)
    p.add_argument('--resolution', type=rc._parse_resolution, help='still WIDTHxHEIGHT; default selected sensor size')
    p.add_argument('--fps', type=positive, help='maximum frame rate; long exposures can lower it')
    p.add_argument('-e', '--exposure', type=positive, help='manual milliseconds')
    p.add_argument('--auto-exposure', action=argparse.BooleanOptionalAction, default=None)
    gain = p.add_mutually_exclusive_group()
    gain.add_argument('-g', '--gain', type=positive, help='analogue gain multiplier')
    gain.add_argument('--iso', '--ISO', type=positive,
                      help='Gain-based ISO scale: ISO 100 = analogue gain 1x.')
    p.add_argument('--auto-wb', action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--rgain', type=positive)
    p.add_argument('--bgain', type=positive)
    p.add_argument('--af-mode', choices=('auto', 'manual'),
                   help='auto: continuous AF; manual requires a lock or LensPosition selection')
    focus = p.add_mutually_exclusive_group()
    focus.add_argument('--af-lock', action='store_true',
                       help='autofocus once, require a successful search, then lock its LensPosition in Manual mode')
    focus.add_argument('--focus-distance', type=rc._parse_focus_distance,
                       help='nominal manual focus distance (mm, cm, m, or inf)')
    focus.add_argument('--lens-position', type=nonnegative,
                       help='manual LensPosition in dioptres, checked against camera limits')
    p.add_argument('-r', '--rotate', type=int, choices=(0, 90, 180, 270))
    for name in ('grayscale', 'inverse', 'preview', 'fullscreen', 'text', 'csv'):
        p.add_argument('--'+name, action=argparse.BooleanOptionalAction, default=None)
    p.add_argument('--preview-width', type=int, default=960)
    p.add_argument('--preview-fps', type=positive, default=10)
    p.add_argument('--preview-view', choices=('follow', 'roi', 'fov'), default='follow')
    p.add_argument('--format', choices=('jpg', 'png'))
    p.add_argument('--quality', type=int)
    p.add_argument('--artist', help='optional image author, or empty to disable artist.txt')
    p.add_argument('--copyright', help='optional image copyright notice')
    p.add_argument('--legacy-copyright', action=argparse.BooleanOptionalAction, default=None,
                   help='use Artist as Copyright when no independent notice is configured')
    r = p.add_mutually_exclusive_group()
    r.add_argument('--roi', type=Path)
    r.add_argument('--fov', action='store_true')
    return p


def parse_args(argv=None):
    p = parser()
    args = resolve_output_level(p.parse_args(argv))
    if args.iso is not None:
        try:
            args.gain = iso_to_analogue_gain(args.iso)
        except ValueError as exc:
            p.error(str(exc))
    def reject(condition, message):
        if condition:
            p.error(message)
    manual = args.af_lock or args.lens_position is not None or args.focus_distance is not None
    reject(manual and args.af_mode == 'auto', 'manual focus options conflict with --af-mode auto')
    reject(args.af_mode == 'manual' and not manual, '--af-mode manual requires --af-lock, --focus-distance or --lens-position')
    if manual:
        args.af_mode = 'manual'
    reject((args.rgain is None) != (args.bgain is None), '--rgain and --bgain must be given together')
    reject(args.rgain is not None and args.auto_wb is True, 'manual gains conflict with --auto-wb')
    reject(args.exposure is not None and args.auto_exposure is True, '--exposure conflicts with --auto-exposure')
    reject(args.camera_number is not None and args.camera_number < 1, '--camera-number starts at 1')
    reject(not 64 <= args.preview_width <= 3840, '--preview-width must be 64..3840')
    reject(not 1 <= args.preview_fps <= 30, '--preview-fps must be 1..30')
    reject(args.quality is not None and not 1 <= args.quality <= 100, '--quality must be 1..100')
    reject(args.once and args.interactive, '--once and --interactive are mutually exclusive')
    return args


def json_safe(value):
    # libcamera Rectangle, Transform, ColorSpace and PixelFormat appear in
    # configuration/mode descriptions; actual numeric metadata stays numeric.
    return json.loads(json.dumps(rc._diagnostic_json(value), default=str, allow_nan=False))


def ask(label, value, convert=str):
    while True:
        try:
            raw = input(f'{label} [{value}]: ').strip()
            return convert(raw) if raw else value
        except (ValueError, argparse.ArgumentTypeError) as exc:
            print(f'Invalid value: {exc}')


def bounded_int(low, high):
    def convert(value):
        result = int(value)
        if not low <= result <= high:
            raise ValueError(f'must be {low}..{high}')
        return result
    return convert


def choice(*values):
    def convert(value):
        result = value.lower()
        if result not in values:
            raise ValueError('choose '+', '.join(values))
        return result
    return convert


def yesno(value):
    if value.lower() not in ('yes', 'no', 'y', 'n'):
        raise ValueError('enter yes or no')
    return value.lower() in ('yes', 'y')


def gain_input(value):
    """Parse an interactive analogue gain, ISO request, or auto selection."""
    text = str(value).strip()
    if text.lower() == 'auto':
        return None, None
    parts = text.split()
    if len(parts) == 2 and parts[0].lower() == 'iso':
        iso = positive(parts[1])
        return iso_to_analogue_gain(iso), iso
    return positive(text), None


def settings_for(args, camera, modes):
    tree, sources = common.resolve_config_tree('rpi', start=Path.cwd(), explicit=args.config)
    key = camera['key']
    settings = common.deep_merge(tree['defaults'], tree['cameras'].get(key, {}))
    settings['name'] = camera['name']
    capture = common.deep_merge(defaults.CAPTURE_DEFAULTS, tree.get('capture', {}))
    settings['transforms'] = common.deep_merge(defaults.TRANSFORM_DEFAULTS, settings.get('transforms', {}))
    if args.rotate is None and 'rotate' not in tree['defaults'].get('transforms', {}) and 'rotate' not in tree['cameras'].get(key, {}).get('transforms', {}):
        settings['transforms']['rotate'] = settings.get('geometry', {}).get('rotation', 0)
    overrides = []
    def put(obj, name, value, source='cli'):
        if value is not None:
            obj[name] = value
            overrides.append({'setting': name, 'source': source, 'value': value})
    for name in ('datetime_dir', 'name', 'prefix', 'digits', 'start'):
        put(capture['still'], name, getattr(args, name))
    if args.csv is not None:
        put(capture['still'], 'metadata_mode', 'csv' if args.csv else 'json')
    if 'artist' not in tree.get('capture', {}):
        capture.pop('artist', None)
    for name in ('artist', 'copyright', 'legacy_copyright'):
        put(capture, name, getattr(args, name))
    capture['artist'], _ = resolve_attribution(capture.get('artist'), '')

    for name, attr in (('enabled', 'preview'), ('fullscreen', 'fullscreen'), ('text', 'text')):
        put(capture['preview'], name, getattr(args, attr))
    for name in ('rotate', 'grayscale', 'inverse'):
        put(settings['transforms'], name, getattr(args, name))
    for name in ('format', 'quality'):
        put(settings.setdefault('image', {}), name, getattr(args, name))
    exp = settings.setdefault('exposure', {})
    wb = settings.setdefault('white_balance', {})
    requested_iso = args.iso
    put(exp, 'auto', args.auto_exposure)
    put(exp, 'analogue_gain', args.gain)
    if args.exposure is not None:
        put(exp, 'auto', False)
        put(exp, 'exposure_ms', args.exposure)
    put(wb, 'auto', args.auto_wb)
    if args.rgain is not None:
        put(wb, 'auto', False)
        put(wb, 'rgain', args.rgain)
        put(wb, 'bgain', args.bgain)
    if args.fps is not None:
        put(settings.setdefault('stream', {}), 'fps', args.fps)
    mode = rc._choose_mode(modes, args.sensor_mode)
    configured = settings.get('resolution')
    resolution = args.resolution or ((configured['width'], configured['height']) if configured else tuple(mode['size']))
    directory = args.output_dir or Path(tree.get('general', {}).get('output_dir', '.'))
    if args.interactive:
        if not sys.stdin.isatty():
            raise ValueError('--interactive requires a terminal')
        directory = Path(ask('Output directory', str(directory)))
        for name, label, convert in (('datetime_dir', 'Timestamped directory (yes/no)', yesno),
                                    ('name', 'Session name', common.validate_filename_part), ('prefix', 'Image prefix', common.validate_filename_part),
                                    ('digits', 'Number digits (1..6)', bounded_int(1, 6))):
            put(capture['still'], name, ask(label, capture['still'][name], convert), 'interactive')
        put(capture['still'], 'start', ask('Starting number', capture['still']['start'], bounded_int(0, 10**capture['still']['digits']-1)), 'interactive')
        def checked_resolution(text):
            size = rc._parse_resolution(text)
            if min(size) < 2 or any(a > b for a, b in zip(size, mode['size'])):
                raise ValueError('resolution must fit selected sensor mode')
            return size
        resolution = ask('Still resolution WIDTHxHEIGHT', resolution, checked_resolution)
        put(exp, 'auto', ask('Automatic exposure (yes/no)', exp.get('auto', True), yesno), 'interactive')
        if not exp['auto']:
            put(exp, 'exposure_ms', ask('Exposure ms', exp.get('exposure_ms', 20.0), positive), 'interactive')
        gain_default = f'ISO {requested_iso:g}' if requested_iso is not None else str(exp.get('analogue_gain') or 'auto')
        while True:
            try:
                gain, requested_iso = gain_input(ask('Analogue gain (auto, multiplier, or ISO N)', gain_default))
                break
            except (ValueError, argparse.ArgumentTypeError) as exc:
                print(f'Invalid value: {exc}')
        if gain is None:
            exp.pop('analogue_gain', None)
        else:
            put(exp, 'analogue_gain', gain, 'interactive')
        if requested_iso is not None:
            overrides.append({'setting': 'requested_iso', 'source': 'interactive', 'value': requested_iso})
        put(wb, 'auto', ask('Automatic WB (yes/no)', wb.get('auto', True), yesno), 'interactive')
        if not wb['auto']:
            put(wb, 'rgain', ask('Rgain', wb.get('rgain', 1.0), positive), 'interactive')
            put(wb, 'bgain', ask('Bgain', wb.get('bgain', 1.0), positive), 'interactive')
        put(settings['image'], 'format', ask('Image format jpg/png', settings['image']['format'], choice('jpg', 'png')), 'interactive')
        put(settings['image'], 'quality', ask('JPEG quality 1..100', settings['image']['quality'], bounded_int(1, 100)), 'interactive')
        put(capture, 'artist', ask('Artist', capture['artist']), 'interactive')
        put(capture['still'], 'metadata_mode', ask('Metadata json/csv', capture['still']['metadata_mode'], choice('json', 'csv')), 'interactive')
    capture['artist'], capture['copyright'] = resolve_attribution(
        capture['artist'], capture.get('copyright'), legacy_copyright=capture.get('legacy_copyright', False))
    settings['resolution'] = dict(zip(('width', 'height'), resolution))
    exp.setdefault('auto', True)
    wb.setdefault('auto', True)
    if not exp['auto'] and 'exposure_ms' not in exp:
        raise ValueError('manual exposure requires --exposure or exposure_ms in rpicam.json')
    if not wb['auto'] and not all(wb.get(k) is not None for k in ('rgain', 'bgain')):
        raise ValueError('manual WB requires both Rgain and Bgain')
    selected_roi, roi_source = None, None
    if not args.fov and (args.roi is not None or settings.get('use_roi', True)):
        if args.roi is None and settings.get('roi') is not None:
            selected_roi = settings['roi']
            roi_source = 'rpicam.json embedded ROI'
        else:
            path = roi.find_roi_file(args.roi)
            if path:
                selected_roi = roi.load_roi(path)
                roi_source = str(path)
        if selected_roi:
            selected_roi = roi.resolve_roi(selected_roi, *resolution)
    settings['use_roi'] = selected_roi is not None
    if selected_roi:
        settings['roi'] = selected_roi
    else:
        settings.pop('roi', None)
    tree['cameras'][key] = settings
    tree['capture'] = capture
    tree['general']['output_dir'] = str(directory)
    common.validate_config(tree, 'rpi', resolved=False)
    common.effective_camera(tree, 'rpi', key)
    return dict(tree=tree, settings=settings, capture=capture, directory=directory, mode=mode,
                resolution=resolution, roi=selected_roi, roi_source=roi_source, sources=sources,
                overrides=overrides, requested_iso=requested_iso)


def roi_bounds(selection):
    if selection is None:
        return None
    a = selection['roi']['absolute']
    return a['x0'], a['y0'], a['width'], a['height']


def saved_image(frame, settings, bounds):
    return transform_image(crop_image(frame, bounds), settings['transforms'], settings.get('geometry')).copy()


def preview_bounds(bounds, full_resolution, shape):
    if bounds is None:
        return None
    x, y, w, h = bounds
    fw, fh = full_resolution
    ph, pw = shape[:2]
    x0, y0 = round(x * pw / fw), round(y * ph / fh)
    x1, y1 = round((x+w) * pw / fw), round((y+h) * ph / fh)
    x0, y0 = min(pw-1, x0), min(ph-1, y0)
    x1, y1 = min(pw, max(x0+1, x1)), min(ph, max(y0+1, y1))
    return x0, y0, x1-x0, y1-y0


def preview_image(frame, settings, bounds, full_resolution, roi_view):
    region = preview_bounds(bounds, full_resolution, frame.shape)
    image = frame.copy()
    if region:
        x, y, w, h = region
        if roi_view:
            image = crop_image(image, region)
        else:
            cv2.rectangle(image, (x, y), (x+w-1, y+h-1), (0, 220, 0), 1)
    return transform_image(image, settings['transforms'], settings.get('geometry'))


def keyboard_sections(af_supported, paused=False):
    controls = (('+ / -', 'Exposure'), ('. (dot)', '20 ms'), ('0', 'Auto exposure'),
                ('W', 'White balance in terminal'))
    if af_supported:
        controls += (('A', 'Focus in terminal'),)
    return (
        ('Capture | PAUSED' if paused else 'Capture',
         (('S', 'Save the live still or paused preview'), ('Space / Enter', 'Capture a new still'),
          ('?', 'Hide help'), ('Q / Esc', 'Quit'))),
        ('Preview', (('P', 'Pause / resume'), ('F', 'Fullscreen'), ('V', 'FOV / ROI'),
                     ('R', 'Rotate'), ('G', 'Gray'), ('I', 'Inverse'), ('T', 'Status text'))),
        ('Camera', controls),
    )


@lru_cache(maxsize=24)
def fitted_keyboard_panel(width, height, sections, compact):
    panel = shortcut_panel(width, sections, compact=compact)
    if panel.shape[0] <= height:
        return panel
    scaled_width = max(1, round(width*height/panel.shape[0]))
    fitted = cv2.resize(panel, (scaled_width,height), interpolation=cv2.INTER_AREA)
    fitted.setflags(write=False)
    return fitted


def paint_keyboard(canvas, sections, *, compact):
    height,width = canvas.shape[:2]
    panel = fitted_keyboard_panel(width, height, sections, compact)
    if not compact:
        cv2.convertScaleAbs(canvas, dst=canvas, alpha=.42)
    left = (width-panel.shape[1])//2
    canvas[-panel.shape[0]:,left:left+panel.shape[1]] = panel


def preview_window_size(image_size, screen):
    """Size the display window to the current view without padding its pixels."""
    width, height = image_size
    scale = min(1100/width, 800/height,
                max(1, screen[0]-80)/width, max(1, screen[1]-100)/height)
    return max(1, round(width*scale)), max(1, round(height*scale))


def apply_frame_settings(settings, record):
    exposure = settings['exposure']
    requested = record['exposure']['requested_us']
    gain = record['configured_analogue_gain']
    exposure['auto'] = requested is None
    if requested is None:
        exposure.pop('exposure_ms', None)
    else:
        exposure['exposure_ms'] = requested / 1000
    if gain is None:
        exposure.pop('analogue_gain', None)
    else:
        exposure['analogue_gain'] = gain
    wb = record['white_balance']
    settings['white_balance']['auto'] = wb['mode'] == 'auto'
    if wb['requested_colour_gains'] is not None:
        red, blue = wb['requested_colour_gains']
        settings['white_balance'].update(rgain=red, bgain=blue)


def update_settings(config, cap):
    apply_frame_settings(config['settings'], cap._snapshot())


def make_snapshot(config, camera, record, image, received, number, session_id, log, started, start_mono, args):
    still = config['capture']['still']
    stem = f'{session_id}_{number:0{still["digits"]}d}'
    snapshot = common.committed_config(config['tree'], 'rpi', tool='camera.py', stem=stem, hardware_key=camera['key'])
    recorded = snapshot['cameras'][camera['key']]
    apply_frame_settings(recorded, record)
    # A resolved session may explicitly return to auto gain after inheriting a
    # fixed default. Keep other cameras' inherited values when exporting it.
    inherited = snapshot['defaults'].get('exposure', {})
    if record['configured_analogue_gain'] is None and 'analogue_gain' in inherited:
        gain = inherited.pop('analogue_gain')
        for key, settings in snapshot['cameras'].items():
            if key != camera['key']:
                settings.setdefault('exposure', {}).setdefault('analogue_gain', gain)
    name = storage.image_name(number, still, config['settings']['image']['format'])
    meta = f'rpicam-{stem}.json'
    snapshot['general']['output_dir'] = '.'
    for settings in (snapshot['defaults'], *snapshot['cameras'].values()):
        if 'roi' in settings:
            settings['roi'] = portable_roi(settings['roi'])
    snapshot['config_meta'].update(tool_version=VERSION, sources=config['portable_sources'],
                                  overrides=deepcopy(config['overrides']), path_style='dataset-relative')
    camera_identity = {key: camera[key] for key in ('model', 'key', 'num') if key in camera}
    record = dict(record, camera=camera_identity,
                  frame_metadata=portable_request_metadata(record['frame_metadata']))
    snapshot['session'].update(id=session_id, started_at=started,
        capture={'number': number, 'number_text': f'{number:0{still["digits"]}d}', 'image_file': name,
                 'snapshot_file': meta, 'log_file': log.name, 'frame_received_at': received,
                 'pixel_source': record.get('pixel_source', 'main'),
                 'elapsed_s': time.monotonic()-start_mono, 'width': image.shape[1], 'height': image.shape[0]},
        readback={'observed_at': received, 'synchronized_with_image': True,
                  'controls': record['frame_metadata'], 'camera': camera_identity, 'details': record},
        applied_roi=portable_roi(config['roi']),
        options={'force': args.force, 'once': args.once, 'interactive': args.interactive,
                 'roi_source': config['portable_roi_source'], 'requested_iso': config['requested_iso'],
                 'af_request': {k: getattr(args, k) for k in ('af_mode', 'af_lock', 'focus_distance', 'lens_position')},
                 'sensor_mode': record['sensor_mode'], 'stream_configuration': record['stream_configuration'],
                 'focus_distance_is_nominal': True, 'active_controls': record.get('requested_controls')})
    return json_safe(snapshot), name, meta


def write_shot(directory, image, snapshot, name, meta, settings, attribution, force, csv_state):
    # Runs in one worker; all arrays, settings and metadata are owned copies.
    snapshot['session']['capture']['save_started_at'] = datetime.now().astimezone().isoformat(timespec='milliseconds')
    session = snapshot['session']
    capture = session['capture']
    readback = session['readback']
    metadata = capture_metadata(
        software=f'Camera RPi {VERSION}', acquired_at=capture['frame_received_at'],
        camera=readback['camera'], actual=readback['controls'],
        session_id=session['id'], number=capture['number'],
        white_balance_mode=readback['details'].get('white_balance', {}).get('mode'))
    artist, copyright_notice = attribution
    image_bytes = storage.encode_image(image, settings['format'], settings['quality'], artist,
                                       metadata=metadata, copyright=copyright_notice)
    snapshot['session']['capture']['encoded_at'] = datetime.now().astimezone().isoformat(timespec='milliseconds')
    if csv_state is not None:
        snapshot['session']['capture']['csv_file'] = csv_state['filename']
        snapshot['session']['capture']['snapshot_file'] = csv_state['snapshot_file']
        meta = csv_state['snapshot_file']
    return storage.save_capture(directory, name, meta, image_bytes, snapshot, force=force, csv_state=csv_state)


def record_failure(cap, error, report):
    rc._write_failure_report(None, cap, error)
    flush_diagnostics(cap, report)


def flush_diagnostics(cap, report):
    while cap.failure_records:
        record = cap.failure_records.pop(0)
        record['tool'] = 'camera.py'
        report.write('Control diagnostic: '+json.dumps(json_safe(record)))


def control_menu(cap, key, config, report):
    before_wb = deepcopy(cap.wb_state)
    try:
        rc._interactive_settings(cap, key)
    except (ValueError, RuntimeError, EOFError) as exc:
        report.write(f'Setting failed: {exc}')
        record_failure(cap, exc, report)
        if key in (ord('w'), ord('W')):
            try:
                cap.picam.cancel_all_and_flush()
                gains = before_wb.get('requested_colour_gains') or (None, None)
                cap.set_white_balance(before_wb['mode'] == 'auto', *gains)
                report.write('Previous white balance restored and verified.')
            except Exception as restore:
                report.write(f'WB restore failed: {restore}; retry W before capture.')
    finally:
        update_settings(config, cap)
        config['overrides'].append({'setting': 'controls', 'source': 'interactive', 'value': cap.requested_controls()})
        flush_diagnostics(cap, report)
        report.write(cap.status_text())
        print('Return keyboard focus to the preview window.')


def configure_camera(cap, config, args, report):
    """Retry out-of-range terminal settings against the configured mode's limits."""
    while True:
        try:
            return cap.configure(config['mode'], config['resolution'], config['settings'], af_mode=args.af_mode,
                af_lock=args.af_lock, lens_position=args.lens_position, focus_distance=args.focus_distance)
        except (ValueError, RuntimeError) as exc:
            if not args.interactive or not hasattr(cap, 'controls'):
                raise
            text = str(exc)
            if 'ExposureTime' in text:
                control, block, fields, scale = 'ExposureTime', 'exposure', ('exposure_ms',), 1000
                limits = cap.exposure_limits
            elif 'AnalogueGain' in text:
                control, block, fields, scale = 'AnalogueGain', 'exposure', ('analogue_gain',), 1
                limits = cap.gain_limits
                config['requested_iso'] = None
            elif 'ColourGains' in text:
                control, block, fields, scale = 'ColourGains', 'white_balance', ('rgain', 'bgain'), 1
                limits = rc._bounds(cap.controls, control)
            else:
                raise
            report.write('Invalid interactive setting: '+text)
            def bounded(text):
                value = positive(text)
                rc._checked(value*scale, limits, control)
                return value
            for field in fields:
                # No invalid default: Enter re-prompts rather than resubmitting
                # a value already rejected by the camera's actual mode limits.
                while True:
                    try:
                        value = bounded(input(f'{field} ({limits[0]/scale:g}..{limits[1]/scale:g}): ').strip())
                        break
                    except (ValueError, RuntimeError, argparse.ArgumentTypeError) as bad:
                        print(bad)
                config['settings'][block][field] = value
                config['overrides'].append({'setting': field, 'source': 'interactive-retry', 'value': value})


def run(args, report, *, factory=None, cameras=None, window_factory=PreviewWindow):
    cameras = rc.camera_rpi.discover_cameras(index=args.camera, device=args.device) if cameras is None else cameras
    if args.list_cameras:
        rc._print_cameras(cameras)
        return 0
    camera = rc._select_camera(cameras, index=args.camera, device=args.device, camera_number=args.camera_number)
    cap = None
    window = None
    pending = None
    camera_lock = threading.Lock()
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='rpicam-save')
    failed = False
    try:
        cap = StillCapture(camera, factory=factory, preview_width=args.preview_width, fps=args.fps)
        if args.list_modes:
            for number, mode in enumerate(cap.modes):
                print(number, json.dumps(json_safe(mode)))
            return 0
        config = settings_for(args, camera, cap.modes)
        settings, capture = config['settings'], config['capture']
        cap.target_fps = settings.get('stream', {}).get('fps')
        config['directory'].mkdir(parents=True, exist_ok=True)
        still = capture['still']
        session_id, directory, log = storage.create_session_paths(config['directory'], still, force=args.force)
        config['directory'] = directory
        config['portable_sources'] = portable_config_sources(config['sources'], root=directory)
        roi_source = config['roi_source']
        config['portable_roi_source'] = (
            portable_config_sources([roi_source], root=directory)[0]
            if roi_source and roi_source != 'rpicam.json embedded ROI' else roi_source)
        attribution = capture['artist'], capture['copyright']
        report.attach(log)
        width, height = config['resolution']
        report.write(f'Camera RPi {VERSION} | {camera["model"]} #{camera["num"]} | {width}x{height} still')
        if args.verbose:
            report.write('Config sources: '+', '.join(report.path(p) for p in config['sources']))
            report.write('Resolved settings: '+json.dumps(json_safe(settings)))
            report.write('Sensor mode: '+json.dumps(json_safe(config['mode'])))
            report.write('CLI overrides: '+json.dumps(json_safe(config['overrides'])))
        configure_camera(cap, config, args, report)
        if args.verbose:
            report.write('Stream configuration: '+json.dumps(cap.actual_configuration))
        try:
            cap.start()
        except RuntimeError:
            if not cap.started or args.once or not sys.stdin.isatty():
                raise
            report.write('Startup focus failed; choose another focus setting in the terminal.')
            control_menu(cap, ord('a'), config, report)
        _, frame = cap.read()
        frame_received = datetime.now().astimezone().isoformat(timespec='milliseconds')
        report.write(cap.status_text() + f' | AG {cap.metadata.get("AnalogueGain")}')
        if args.debug:
            report.write('Initial frame metadata: '+json.dumps(json_safe(cap.metadata)))
        if args.interactive and cap.af_supported:
            control_menu(cap, ord('a'), config, report)
        update_settings(config, cap)
        bounds = roi_bounds(config['roi'])
        number = still['start']
        if not args.force and args.start is None:
            previous = storage.existing_numbers(directory, still, settings['image']['format'])
            if previous:
                number = max(number, previous[-1]+1)
        storage.image_name(number, still, settings['image']['format'])
        csv_state = None
        if still['metadata_mode'] == 'csv':
            stem = f'rpicam-{session_id}_{number:0{still["digits"]}d}'
            csv_state = dict(filename=stem+'.csv', snapshot_file=stem+'.json', committed=False)
        if capture['preview']['enabled'] and not args.once:
            flags = cv2.WINDOW_NORMAL | cv2.WINDOW_KEEPRATIO | cv2.WINDOW_GUI_NORMAL
            window = window_factory('Camera RPi', fullscreen=capture['preview']['fullscreen'], flags=flags)
            # HighGUI can report a temporary 98x28 image area before mapping.
            window.minimum_image_size = (160, 120)
        if window is None and not args.once and not sys.stdin.isatty():
            raise ValueError('interactive capture requires a preview window or terminal; use --once')
        started = datetime.now().astimezone().isoformat()
        start_mono = time.monotonic()
        roi_view = bounds is not None and args.preview_view != 'fov'
        text = capture['preview']['text']
        help_sections = {paused: keyboard_sections(cap.af_supported, paused) for paused in (False, True)}
        status = 'READY'
        paused = show_help = False
        dirty = True
        next_preview = 0.0
        window_aspect = None
        display_size = None
        captured_preview = None
        review_until = 0.0
        if not args.once:
            report.write('? help in preview | P pause/resume | S save | Space/Enter capture | Q/Esc quit')

        def acquire_and_write(number, pair):
            with camera_lock:
                try:
                    full, record, received = cap.capture_still(include_preview=pair)
                except BaseException:
                    cap.picam.cancel_all_and_flush()
                    raise
                paired = cap.take_capture_preview()
                image = saved_image(full, settings, bounds)
                snapshot, name, meta = make_snapshot(config, camera, record, image, received, number,
                    session_id, log, started, start_mono, args)
            saved = write_shot(directory, image, snapshot, name, meta,
                               deepcopy(settings['image']), attribution, args.force, csv_state)
            return saved, paired

        def save_paused(number):
            # The preview record belongs to this lores frame even after a
            # subsequent camera control read or fresh still capture.
            record = dict(cap.preview_record, sensor_mode=cap.sensor_mode,
                          stream_configuration=cap.actual_configuration, pixel_source='lores')
            region = preview_bounds(bounds, config['resolution'], frame.shape) if roi_view else None
            image = saved_image(frame, settings, region)
            snapshot, name, meta = make_snapshot(config, camera, record, image, frame_received, number,
                session_id, log, started, start_mono, args)
            snap = snapshot['session']
            snap['capture'].update(pixel_source='paused-preview', preview_xywh=region)
            if region is None:
                snap['applied_roi'] = None
            def save():
                saved = write_shot(directory, image, snapshot, name, meta,
                                   deepcopy(settings['image']), attribution, args.force, csv_state)
                return saved, None
            return executor.submit(save)

        def render():
            nonlocal window_aspect
            if window is not None:
                showing_capture = captured_preview is not None and not paused
                shown = preview_image(captured_preview if showing_capture else frame, settings, bounds,
                                      config['resolution'], roi_view)
                shown_size = (shown.shape[1], shown.shape[0])
                if hasattr(window, 'normal') and hasattr(window, 'screen') and shown_size != window_aspect:
                    window.normal = preview_window_size(shown_size, window.screen)
                    if not window.fullscreen:
                        if window_aspect is not None and shown_size[0]*window_aspect[1] != window_aspect[0]*shown_size[1]:
                            cv2.destroyWindow(window.name)
                            window._open()
                        else:
                            cv2.resizeWindow(window.name, *window.normal)
                    window_aspect = shown_size
                lines = []
                paused_label = f'PAUSED - preview {shown_size[0]}x{shown_size[1]}' if paused else None
                if paused_label and not show_help:
                    lines.append(paused_label)
                if status != 'READY':
                    lines.append(status)
                if showing_capture:
                    lines.append('Capture preview (same sensor frame as the still)')
                if text and not show_help:
                    lines += [f'Frame {number:0{still["digits"]}d}', '' if showing_capture else cap.status_text(),
                              f'SAVE {"ROI" if bounds else "FOV"} | VIEW {"ROI" if roi_view else "FOV"} | R {settings["transforms"]["rotate"]}']
                commands = (('?', 'Help'), ('P', 'Resume' if paused else 'Pause'),
                            ('S', 'Save frozen preview' if paused else 'Capture & save'))
                sections = help_sections[paused] if show_help else (('', commands),)
                options = {}
                if isinstance(window, PreviewWindow):
                    options['overlay'] = lambda canvas: paint_keyboard(canvas, sections, compact=not show_help)
                window.show(shown, lines,
                            (0, 200, 255) if pending or status == 'SAVING' else None, **options)

        while True:
            if pending is not None and pending.done():
                try:
                    result, captured_preview = pending.result()
                    review_until = time.monotonic() + .75
                    report.write(f'SAVED {result["session"]["capture"]["image_file"]}; completed_at={datetime.now().astimezone().isoformat()}')
                    number += 1
                    status = 'READY'
                except Exception as exc:
                    failed = True
                    status = 'ERROR: '+str(exc)
                    report.write(status)
                    record_failure(cap, exc, report)
                    if isinstance(exc, storage.CaptureRollbackError):
                        raise
                finally:
                    pending = None
                    dirty = True
                if args.once:
                    break
                if number >= 10**still['digits']:
                    report.write('NUMBER LIMIT: session completed.')
                    break
            if args.once:
                if pending:
                    time.sleep(.01)
                    continue
                key = 32
            elif window:
                if captured_preview is not None and time.monotonic() >= review_until:
                    captured_preview = None
                    dirty = True
                if isinstance(window, PreviewWindow):
                    size = window.size()
                    if size != display_size:
                        display_size = size
                        dirty = True
                if not paused and time.monotonic() >= next_preview and camera_lock.acquire(blocking=False):
                    try:
                        _, frame = cap.read()
                        frame_received = datetime.now().astimezone().isoformat(timespec='milliseconds')
                    except RuntimeError as exc:
                        status = 'ERROR: '+str(exc)
                        report.write(status)
                        record_failure(cap, exc, report)
                    finally:
                        camera_lock.release()
                    next_preview = time.monotonic()+1/args.preview_fps
                    dirty = True
                if dirty:
                    render()
                    dirty = False
                key = cv2.waitKey(10) & 0xff
                if window.is_closed():
                    break
            else:
                if pending:
                    time.sleep(.01)
                    continue
                command = input('Enter=photo, Q=quit, A=focus, W=WB, or shortcut: ').strip()
                key = ord(command[0]) if command else 13
            if key in (27, ord('q'), ord('Q')):
                break
            if key == ord('?') and window:
                show_help = not show_help
                dirty = True
                continue
            if key in (ord('p'), ord('P')) and window:
                paused = not paused
                next_preview = 0.0
                dirty = True
                continue
            if pending is not None:
                continue
            if key != 255:
                dirty = True
            if key in (32, 10, 13, ord('s'), ord('S')):
                try:
                    storage.image_name(number, still, settings['image']['format'])
                    preview_save = paused and key in (ord('s'), ord('S'))
                    status = 'SAVING PREVIEW' if preview_save else 'SAVING'
                    render()
                    if window:
                        cv2.waitKey(1)
                    captured_preview = None
                    pending = (save_paused(number) if preview_save else
                               executor.submit(acquire_and_write, number, window is not None and not paused))
                except (ValueError, RuntimeError, cv2.error) as exc:
                    failed = True
                    status = 'ERROR: '+str(exc)
                    report.write(status)
                    record_failure(cap, exc, report)
                    if args.once:
                        break
            elif key in (ord('v'), ord('V')):
                roi_view = not roi_view if bounds else False
            elif key in (ord('t'), ord('T')):
                text = not text
            elif key in (ord('f'), ord('F')) and window:
                window.toggle_fullscreen()
            elif key in (ord('r'), ord('R'), ord('g'), ord('G'), ord('i'), ord('I')):
                transforms = settings['transforms']
                if key in (ord('r'), ord('R')):
                    transforms['rotate'] = (transforms['rotate']+90) % 360
                else:
                    attr = 'grayscale' if key in (ord('g'), ord('G')) else 'inverse'
                    transforms[attr] = not transforms[attr]
                config['overrides'].append({'setting': 'transforms', 'source': 'preview', 'value': deepcopy(transforms)})
            elif key in (ord('a'), ord('A'), ord('w'), ord('W')):
                control_menu(cap, key, config, report)
            elif key in (ord('+'), ord('='), ord('-'), ord('_'), ord('.'), ord('0')):
                old = cap.manual_us
                try:
                    if key in (ord('.'), ord('0')):
                        cap.set_exposure(20 if key == ord('.') else None)
                        cap.read(record_preview=False)
                    else:
                        cap.step_exposure(1 if key in (ord('+'), ord('=')) else -1)
                    update_settings(config, cap)
                    config['overrides'].append({'setting': 'exposure', 'source': 'preview', 'value': deepcopy(settings['exposure'])})
                    report.write(cap.status_text())
                except (ValueError, RuntimeError) as exc:
                    status = 'ERROR: '+str(exc)
                    report.write(status)
                    record_failure(cap, exc, report)
                    try:
                        cap.set_exposure(None if old is None else old/1000)
                        cap.read(record_preview=False)
                    except Exception as restore:
                        report.write(f'Exposure restore failed: {restore}; adjust before capture.')
        return 1 if failed else 0
    finally:
        try:
            executor.shutdown(wait=True)
            if pending is not None:
                try:
                    result, _ = pending.result()
                    report.write('SAVED during shutdown: '+result['session']['capture']['image_file'])
                except Exception as exc:
                    report.write('SAVE FAILED during shutdown: '+str(exc))
                    raise
        finally:
            try:
                if cap:
                    flush_diagnostics(cap, report)
                    cap.release()
            finally:
                if window:
                    window.close()


def main(argv=None):
    args = parse_args(argv)
    configure_pi_logging(args.debug)
    report = Reporter(absolute=args.absolute_paths)
    try:
        return run(args, report)
    except (KeyboardInterrupt, EOFError):
        report.write('Interrupted; pending save finished and camera released.')
        return 130
    except Exception as exc:
        report.write('ERROR: '+str(exc))
        if args.debug:
            traceback.print_exc()
        return 1
    finally:
        report.close()


if __name__ == '__main__':
    raise SystemExit(main())
