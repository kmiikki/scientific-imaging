"""Explicit Windows/Linux LE command loop; existing Linux CLI is unchanged."""
import argparse
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import sys
import threading
import traceback
import time

from camera_shared.backends.usb import camera_usb, camera_usb_windows as windows
from camera_shared.config_discovery import camera_tree
from camera_shared.terminal_output import add_output_arguments, resolve_output_level
from capture_common.prompts import Prompts, choose_index
from . import LE_VERSION, video_config
from .config import load_settings
from .le import Recorder, select_advertised_mode, validate_exposure


def arguments(argv=None):
    parser = argparse.ArgumentParser(description='VRECORDER Light Edition (Windows DirectShow / Linux V4L2): FOV preview and exact FOV/ROI recording.')
    parser.add_argument('--version', action='version', version=f'vrecorder_le.py {LE_VERSION}')
    add_output_arguments(parser)
    parser.add_argument('-i', '--interactive', action='store_true', help='Select camera and mode interactively')
    parser.add_argument('--config', help='camera.json overlay (GP/P/WD discovery otherwise)')
    parser.add_argument('--video-config', help='Existing video.json overlay; recording core fields only')
    parser.add_argument('--instance-id', help='Exact Windows PnP instance ID')
    parser.add_argument('--device', help='Linux capture node or stable /dev/v4l/by-id path')
    parser.add_argument('--serial', help='Linux USB serial, combined with camera-key when needed')
    parser.add_argument('--camera-key', help='USB VID:PID; must resolve uniquely')
    parser.add_argument('--width', type=int)
    parser.add_argument('--height', type=int)
    parser.add_argument('--fourcc', choices=('MJPG', 'H264', 'YUYV', 'UYVY', 'NV12'))
    parser.add_argument('--fps', type=float, help='Explicitly advertised FPS value (decimal)')
    parser.add_argument('--exposure', type=float, help='Manual exposure ms (Linux shared controls; Windows currently rejects manual apply)')
    parser.add_argument('--preview', choices=('on', 'off'), help='FOV display yes/no; video.json preview.enabled otherwise')
    parser.add_argument('--preview-width', type=int, help='Display width, aspect ratio preserved')
    parser.add_argument('--preview-fps', type=float, help='Startup preview transport ceiling and display target')
    parser.add_argument('--headless', action='store_true', help='No GUI window; requested preview transport may still drain')
    parser.add_argument('--roi', dest='roi_file', help='Existing shared roi.json; otherwise nearest WD/P/GP resource')
    parser.add_argument('--recording-mode', choices=('fov', 'roi'), help='Next clip view; video.json recording.view otherwise')
    parser.add_argument('--output', help='Output directory')
    parser.add_argument('--duration', help='Optional positive duration seconds')
    parser.add_argument('--auto-record', action='store_true', help='Prepare source and start first clip after measured readiness')
    parser.add_argument('--ffmpeg', default='ffmpeg')
    parser.add_argument('--ffprobe', default='ffprobe')
    parser.add_argument('--auto-exposure', action='store_true', help='Linux automatic exposure')
    parser.add_argument('--gain', type=int, help='Linux native gain units')
    parser.add_argument('--ct', type=int, help='Linux white balance temperature K')
    parser.add_argument('--auto-wb', action='store_true', help='Linux automatic white balance')
    return resolve_output_level(parser.parse_args(argv))


def choose_mode(modes, settings, *, interactive=False):
    """Reuse shared advertised data, without the Linux V4L2 format allowlist."""
    choices = [(m['width'], m['height'], m['pixel_format'], fps) for m in modes for fps in m.get('fps', [])
               if 'width' in m and 'height' in m and m['pixel_format'] in ('MJPG', 'H264', 'YUYV', 'UYVY', 'NV12')]
    if not choices:
        raise ValueError('No explicitly advertised LE-compatible capture modes')
    res, stream = settings.get('resolution', {}), settings.get('stream', {})
    requested = (res.get('width'), res.get('height'), stream.get('fourcc'), stream.get('fps'))
    matches = [i for i, mode in enumerate(choices) if all(value is None or value == mode[j]
                                                        for j, value in enumerate(requested))]
    if interactive:
        index = choose_index(Prompts({}, read=input, write=print), 'Mode',
                             [f'{w}x{h} {fmt} @ {fps} fps' for w,h,fmt,fps in choices], matches[0] if matches else 0)
    else:
        if not all(value is not None for value in requested) or len(matches) != 1:
            raise ValueError('Supply a complete explicitly advertised mode or use -i')
        index = matches[0]
    return choices[index]


def prepare(args):
    linux = os.name != 'nt' and sys.platform.startswith('linux')
    if os.name != 'nt' and not linux:
        raise ValueError('LE supports Windows DirectShow and Linux V4L2')
    ffmpeg, ffprobe = shutil.which(args.ffmpeg), shutil.which(args.ffprobe)
    if not ffmpeg or not ffprobe:
        raise ValueError('Both FFmpeg and FFprobe must already be installed and on PATH')
    tree, camera_records, _ = camera_tree(explicit=args.config)
    app, app_records, _ = video_config.load(explicit=args.video_config)
    selector = {**tree.get('selector', {}), **app.get('camera', {}).get('selector', {})}
    if linux:
        from .le_linux import discover
        selector.update({k: v for k, v in {'device': args.device, 'serial': args.serial,
                        'key': args.camera_key, 'instance_id': args.instance_id}.items() if v is not None})
        camera, modes = discover(selector, interactive=args.interactive)
    else:
        if args.device or args.serial:
            raise ValueError('Linux --device/--serial selectors are unavailable on Windows')
        instance = args.instance_id or selector.get('instance_id')
        key = args.camera_key or selector.get('key')
        if any(selector.get(k) for k in ('device', 'by_id', 'serial')):
            raise ValueError('Windows LE selector uses instance_id / camera-key; Linux path or unavailable serial selector cannot be ignored')
        cameras = [c for c in camera_usb.discover_cameras()
                   if (not instance or (c.get('instance_id') or '').casefold() == instance.casefold())
                   and (not key or c['key'].casefold() == key.casefold())]
        if not cameras:
            raise ValueError('No matching Windows USB camera')
        if args.interactive:
            camera = cameras[choose_index(Prompts({}, read=input, write=print), 'Camera',
                             [f"{c['name']} {c['key']} {c.get('instance_id')}" for c in cameras])]
        elif len(cameras) == 1:
            camera = cameras[0]
        else:
            raise ValueError('Ambiguous camera selection; supply --instance-id or use -i')
        device = windows._directshow_device(camera, ffmpeg)
        if not device or not device.get('alternative_name'):
            raise ValueError('Cannot resolve exact DirectShow alternative moniker')
        camera = {**camera, 'alternative_name': device['alternative_name']}
        listing = windows._run([ffmpeg, '-hide_banner', '-f', 'dshow', '-list_options', 'true',
                                '-i', 'video=' + camera['alternative_name']])
        modes = windows._parse_dshow_modes(listing.stdout + '\n' + listing.stderr) if listing else []
    args._video_camera_settings = app.get('camera', {}).get('settings', {})
    if args.fps is None:
        args.fps = app.get('recording', {}).get('fps')
    settings, _ = load_settings(camera, args)
    chosen = choose_mode(modes, settings, interactive=args.interactive)
    mode = select_advertised_mode(modes, *chosen)
    exposure = settings.get('exposure', {})
    requested_exposure = exposure.get('exposure_ms') if exposure.get('auto') is False else None
    validate_exposure(requested_exposure, mode)
    control_adapter = None
    if linux:
        from .le_linux import LinuxControls
        control_adapter = LinuxControls(camera, settings, mode)
        controls = control_adapter.metadata
    else:
        if exposure.get('auto') is False:
            raise ValueError('Manual control application is not implemented in M1; use driver controls and verify separately. Exposure was not applied.')
        if settings.get('white_balance', {}).get('auto') is False or 'gain' in exposure:
            raise ValueError('Manual WB/gain application is not implemented in M1; configured controls cannot be silently ignored')
        # M1 does not claim to apply driver defaults. Controls are unknown after open.
        controls = {name: {'requested': settings.get(name), 'actual': None, 'verification': 'unknown-not-applied-by-M1'}
                    for name in ('exposure', 'white_balance')}
        controls['gain'] = {'requested': exposure.get('gain'), 'actual': None, 'verification': 'unknown-not-applied-by-M1'}
    recording = app.get('recording', {})
    if recording.get('recordings', 1) != 1 or app.get('motion', {}).get('resources'):
        raise ValueError('Repeated automatic recordings / motion programs are outside LE')
    duration = args.duration or recording.get('duration_s')
    output = args.output or app.get('output', {}).get('directory') or Path.cwd() / 'recordings'
    preview = app.get('preview', {})
    enabled = args.preview == 'on' if args.preview is not None else preview.get('enabled', True)
    recorder = Recorder(camera, mode, output, ffmpeg=ffmpeg, ffprobe=ffprobe, controls=controls,
                        roi_file=args.roi_file or recording.get('roi'),
                        recording_mode=args.recording_mode or recording.get('view', 'fov'),
                        preview=enabled, preview_width=args.preview_width if args.preview_width is not None else preview.get('width', 640),
                        preview_fps=args.preview_fps if args.preview_fps is not None else preview.get('fps', 10),
                        headless=args.headless, backend='v4l2' if linux else 'dshow', control_adapter=control_adapter)
    recorder.config_provenance = {'files': camera_records + app_records, 'cli_overrides':
                                 {k: str(v) for k, v in vars(args).items() if v is not None and not k.startswith('_')}}
    print(f'VRECORDER LE {LE_VERSION}')
    if args.verbose:
        paths = ', '.join(r['path'] for r in camera_records + app_records)
        print('Config sources:', paths or 'built-in defaults + CLI')
        print('Resolved camera settings:', json.dumps(settings, default=str))
        print('Preview:', json.dumps(recorder.preview.status()))
    if args.debug:
        print(f'Backend: {"V4L2" if linux else "DirectShow"}; FFmpeg: {ffmpeg}; FFprobe: {ffprobe}')
    print(f'Source: {camera["name"]}, {mode.width}x{mode.height} {mode.pixel_format} @ {mode.fps} fps')
    print('Controls: shared V4L2 settings prepared; applied/read back at source open.' if linux else
          'Controls: actual exposure/WB unknown; M1 does not apply controls. Preview: full FOV, independently controlled.')
    spatial = recorder.spatial.summary()
    resource = spatial['roi_resource']
    source = resource['source'] or {}
    print(f"Recording: {spatial['recording_mode'].upper()}, {spatial['recorded_width']}x{spatial['recorded_height']}")
    if spatial['crop_bounds'] is not None or args.verbose:
        print(f"ROI: {source.get('path', 'none')} [{resource['status']}], bounds={spatial['crop_bounds']}")
    if resource['reason'] and resource['status'] != 'NOT_FOUND':
        print('WARNING: ROI unavailable: ' + resource['reason'], file=sys.stderr)
    print('Commands: preview on/off/status/width PIXELS/fps VALUE; start [duration seconds], stop, status, recording fov/roi, roi show, roi load FILE, close / exit. Integrity coverage: reduced.')
    return recorder, duration, args.auto_record or recording.get('auto_record', False)


def command(recorder, text, duration, sequence):
    words = text.strip().split()
    if not words:
        return False, sequence
    action = words[0].casefold()
    if action == 'start' and len(words) in (1, 3):
        if len(words) == 3 and words[1] != 'duration':
            raise ValueError('Use start duration SECONDS')
        # A new UI invocation in the same output directory must not keep
        # requesting record0001. Failed reservations are identities too.
        existing = []
        if recorder.output.is_dir():
            for path in recorder.output.iterdir():
                match = re.match(r'\.?record(\d+)(?:\.|$)', path.name)
                if match:
                    existing.append(int(match[1]))
        sequence = max([sequence, *existing]) + 1
        recorder.start(f'record{sequence:04d}', words[2] if len(words) == 3 else duration)
        recorder.metadata['config_provenance'] = recorder.config_provenance
        print('Preparing source; recording queued; success awaits verified input and recorded frames.')
    elif action == 'stop' and len(words) == 1:
        recorder.stop()
        if recorder.result.get('status') == 'cancelled_before_recording':
            print('Preparation cancelled; no video published.')
        else:
            print('Recording completed with integrity warnings. Video published successfully.')
    elif action == 'preview':
        if len(words) == 2 and words[1] == 'status':
            print(json.dumps(recorder.preview.status(), default=str, indent=2))
        elif len(words) == 2 and words[1] in ('on', 'off'):
            print(json.dumps(recorder.set_preview(words[1]), default=str, indent=2))
        elif len(words) == 3 and words[1] in ('width', 'fps'):
            print(json.dumps(recorder.set_preview(words[1], words[2]), default=str, indent=2))
        else:
            raise ValueError('Use preview on/off/status/width PIXELS/fps VALUE; LE preview always shows FOV')
    elif action == 'recording' and len(words) == 2:
        print(json.dumps(recorder.set_recording_mode(words[1].casefold()), default=str, indent=2))
    elif action == 'roi' and len(words) == 2 and words[1] == 'show':
        print(json.dumps(recorder.spatial.summary(), default=str, indent=2))
    elif action == 'roi' and len(words) >= 3 and words[1] == 'load':
        path = text.strip().split(None, 2)[2]
        if len(path) >= 2 and path[0] == path[-1] and path[0] in ('\"', "'"):
            path = path[1:-1]
        print(json.dumps(recorder.load_roi(path), default=str, indent=2))
    elif action == 'status' and len(words) == 1:
        print(json.dumps(recorder.status(), default=str, indent=2))
    elif action in ('close', 'exit', 'quit') and len(words) == 1:
        recorder.close()
        return True, sequence
    else:
        raise ValueError('Unknown command; use start [duration SECONDS], stop, status, recording fov/roi, roi show/load FILE, close')
    return False, sequence


def main(argv=None):
    args = arguments(argv)
    stopped = threading.Event()
    previous = None
    if os.name != 'nt' and threading.current_thread() is threading.main_thread():
        previous = signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    try:
        cleanup_errors = []
        result = _run(args, stopped, cleanup_errors)
        return 1 if cleanup_errors else result
    finally:
        if previous is not None:
            signal.signal(signal.SIGTERM, previous)


def _run(args, stopped, cleanup_errors):
    recorder = None
    try:
        recorder, duration, auto = prepare(args)
        if stopped.is_set():
            raise KeyboardInterrupt
        if not auto:
            recorder.open_preview()
        ingress = queue.Queue(maxsize=16)
        command_input = sys.stdin
        def read_commands():
            for line in command_input:
                ingress.put(line)
            ingress.put(None)
        threading.Thread(target=read_commands, daemon=True).start()
        sequence = 0
        if auto:
            _, sequence = command(recorder, 'start', duration, sequence)
        while True:
            if stopped.is_set():
                raise KeyboardInterrupt
            previous_state = recorder.state
            recorder.poll()
            if previous_state == 'STARTING' and recorder.state == 'RECORDING':
                print('Recording started: measured readiness accepted; first key packet selected.')
            if auto and recorder.result and recorder.result.get('status') == 'cancelled_before_recording':
                break
            if auto and recorder.state == 'COMPLETED_WITH_INTEGRITY_WARNINGS':
                print('Recording completed with integrity warnings. Video published successfully.')
                break
            try:
                text = ingress.get(timeout=.05)
            except queue.Empty:
                continue
            if text is None:
                if auto and duration is not None:
                    continue  # headless duration recording must survive stdin EOF
                text = 'close'
            try:
                done, sequence = command(recorder, text, duration, sequence)
                if done:
                    break
            except (ValueError, RuntimeError, FileExistsError) as exc:
                if recorder.state == 'FAILED' or text.strip().casefold() in ('close', 'exit', 'quit'):
                    raise
                print('Rejected: ' + str(exc), file=sys.stderr)
        return 0 if recorder.state != 'FAILED' else 1
    except KeyboardInterrupt:
        if recorder:
            try:
                recorder.close()
                return 0 if recorder.state != 'FAILED' else 1
            except Exception as exc:
                print('Finalization failed: ' + str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print('VRECORDER LE failed: ' + str(exc), file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 1
    finally:
        if recorder:
            try:
                recorder.close()
            except Exception as exc:
                print('Cleanup failed: ' + str(exc), file=sys.stderr)
                cleanup_errors.append(str(exc))


if __name__ == '__main__':
    raise SystemExit(main())
