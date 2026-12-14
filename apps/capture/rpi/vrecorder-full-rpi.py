#!/opt/rpi/bin/python3
"""VRecorder Full RPi: Picamera2 → Full FIFO → PyAV FFV1 → Full MKV publication.

Run entirely with /opt/rpi/bin/python3. Camera/ROI/control option parsing reuses
the existing Pi frontend. No Python 3.14 extension modules are imported here.
Full-specific limits: --queue-mib (64 default, <=512), --queue-frames (64).
"""
import argparse
import importlib.util
import json
from pathlib import Path
import select
import shutil
import signal
import sys
import time
import traceback

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('_full_rpi_controls', HERE/'vrecorder-le-rpi.py')
controls = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = controls
spec.loader.exec_module(controls)
from capture_common.files import atomic_bytes, json_bytes
from camera_shared.terminal_output import configure_pi_logging
from rpi_vrecorder_full.recording import CaptureSession
from rpi_vrecorder_le.preview import Preview

VERSION = "0.1.1"


def parse_args(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if '--version' in argv:
        print(f'vrecorder-full-rpi.py {VERSION}')
        raise SystemExit(0)
    extra = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    extra.add_argument('--queue-mib', type=int, default=64)
    extra.add_argument('--queue-frames', type=int, default=64)
    limits, remaining = extra.parse_known_args(argv)
    if not 1 <= limits.queue_mib <= 512 or not 1 <= limits.queue_frames <= 256:
        extra.error('FIFO limits: 1..512 MiB and 1..256 frames')
    if '--help' in remaining or '-h' in remaining:
        print(__doc__)
    args = controls.parse_args(remaining)
    args.queue_mib, args.queue_frames = limits.queue_mib, limits.queue_frames
    return args


def run(args, *, cameras=None, factory=None):
    configure_pi_logging(args.debug)
    still = controls.still
    cameras = still.rc.camera_rpi.discover_cameras(index=args.camera, device=args.device) if cameras is None else cameras
    if args.list_cameras:
        still.rc._print_cameras(cameras)
        return 0
    camera = still.rc._select_camera(cameras, index=args.camera, device=args.device, camera_number=args.camera_number)
    cap = session = preview = None
    normal = False
    try:
        for name in ('ffmpeg', 'ffprobe'):
            if not shutil.which(name):
                raise RuntimeError(name+' is required')
        if args.ffmpeg != 'ffmpeg' or args.ffprobe != 'ffprobe':
            raise ValueError('Full uses ffmpeg/ffprobe from PATH; set PATH to a matching CLI pair')
        cap = still.rc.PicameraCapture(camera, factory=factory)
        if args.list_modes:
            for i, mode in enumerate(cap.modes):
                print(i, json.dumps(controls.jsonable(mode)))
            return 0
        if args.interactive:
            camera['controls'] = cap.picam.camera_controls
            controls.interactive_controls(args, camera, cap.modes)
            camera.pop('controls', None)
        video, sources, _ = controls.video_config.load(cwd=Path.cwd(), explicit=args.video_config)
        options = controls.choose_output(args, video)
        settings_config = still.settings_for(controls.still_arguments(args), camera, cap.modes)
        settings = settings_config['settings']
        fps = args.fps or video.get('recording', {}).get('fps') or settings.get('stream', {}).get('fps')
        if fps is None:
            raise ValueError('explicit --fps or configured recording FPS required')
        mode, resolution = settings_config['mode'], settings_config['resolution']
        if fps > mode['fps']:
            raise ValueError('FPS exceeds the selected sensor mode')
        period = round(1000000/fps)
        exposure = settings['exposure'].get('exposure_ms') if settings['exposure'].get('auto') is False else None
        if exposure is not None and exposure*1000 > period:
            raise ValueError('manual exposure exceeds the frame period')
        if args.ev is not None:
            settings['exposure']['ev'] = args.ev
        cap.configure(mode, resolution, settings, af_mode=args.af_mode,
                      af_lock=args.af_lock, lens_position=args.lens_position)
        if not cap.frame_limits[0] <= period <= cap.frame_limits[1]:
            raise ValueError('frame period outside camera limits')
        cap.picam.set_controls({'FrameDurationLimits': (period, period)})
        cap._changed()
        cap.actual_configuration = controls.jsonable(cap.picam.camera_configuration())
        cap.start()
        # Existing read() confirms controls, copies pixels, and releases requests
        # in finally before any recording queue or GUI work.
        cap.read(record_preview=False)
        if abs(cap.metadata.get('FrameDuration', 0)-period) > max(50, period*.01):
            raise ValueError('camera FrameDuration readback differs from requested period')
        session = CaptureSession(cap, camera, mode, resolution, fps, options['output'],
                                 roi=options['roi'], view=options['view'],
                                 queue_bytes=args.queue_mib*1024**2, queue_packets=args.queue_frames)
        view = options['view'] if options['preview_view'] == 'follow' else options['preview_view']
        preview = Preview(still, settings, resolution, session.spatial.summary()['crop_bounds'],
                          enabled=options['preview'], width=options['preview_width'],
                          fps=options['preview_fps'], view=view, text_style=args.text_style, headless=args.headless)
        session.open()
        print(f'VRecorder Full RPi {VERSION} | {camera["name"]}, {resolution[0]}x{resolution[1]} RGB888 @ {fps:g} fps', flush=True)
        if args.verbose:
            paths = [record['path'] for record in settings_config['sources'] + sources]
            print('Config sources:', ', '.join(paths) or 'defaults/CLI')
            print('Sensor mode:', json.dumps(controls.jsonable(mode)))
            print('Stream configuration:', json.dumps(cap.actual_configuration, default=str))
            print(f'FIFO limits: {args.queue_mib} MiB, {args.queue_frames} frames')
        if args.debug:
            print('Startup request metadata:', json.dumps(cap.metadata, default=str))
        print('Commands: start [NAME], stop, status, preview on/off, recording fov/roi, close', flush=True)
        auto_pending = options['auto_record']
        if auto_pending and options['duration'] is None:
            raise ValueError('--auto-record requires --duration')
        generation = 0
        start_deadline = time.monotonic()+20
        stdin_eof = False
        while True:
            if session.error:
                raise RuntimeError(session.error)
            session.gate.check()
            if session.gate.records and session.gate.records[-1]['session_status'] == 'failed':
                raise RuntimeError(session.gate.records[-1].get('error', 'recording failed'))
            if auto_pending:
                if session.gate.readiness.summary()['state'] == 'READY':
                    session.start(controls.next_stem(session.output), options['duration'])
                    auto_pending = False
                elif time.monotonic() > start_deadline:
                    raise TimeoutError('camera did not become ready')
            if session.stop_due.is_set():
                result = session.stop()
                print(json.dumps(result), flush=True)
                if options['auto_record']:
                    break
            try:
                preview.poll()
                with session.latest_lock:
                    latest = session.latest
                if latest and latest[0] != generation:
                    generation = latest[0]
                    preview.show(latest[1], session.gate.state)
            except Exception as exc:
                session.event('preview_failed', error=str(exc))
                preview.close()  # Display failure never becomes a recording drop.
            if not stdin_eof and select.select([sys.stdin], [], [], .02)[0]:
                line = sys.stdin.readline()
                if not line:
                    stdin_eof = True
                    if not options['auto_record']:
                        break
                else:
                    words = line.strip().split()
                    try:
                        if words[:1] == ['start'] and len(words) <= 2:
                            session.start(words[1] if len(words) == 2 else controls.next_stem(session.output), options['duration'])
                        elif words == ['stop']:
                            print(json.dumps(session.stop()), flush=True)
                        elif words == ['status']:
                            print(json.dumps(session.status()), flush=True)
                        elif words in (['close'], ['exit'], ['quit']):
                            break
                        elif len(words) == 2 and words[0] == 'preview' and words[1] in ('on', 'off'):
                            preview.set_enabled(words[1] == 'on')
                        elif len(words) == 2 and words[0] == 'recording' and words[1] in ('fov', 'roi'):
                            if session.gate.active:
                                raise RuntimeError('recording view can change only between clips')
                            session.spatial.set_mode(words[1])
                        elif words:
                            raise ValueError('unknown command')
                    except (ValueError, RuntimeError, FileExistsError) as exc:
                        print('Rejected: '+str(exc), file=sys.stderr, flush=True)
            else:
                time.sleep(.01)
        normal = True
        session.close(normal_stop=True)
        result = session.status()
        result['preview'] = preview.status()
        atomic_bytes(session.output/'session.json', json_bytes(result), replace=False)
        return int(bool(session.error or any(r['session_status']=='failed' for r in session.gate.records)))
    except KeyboardInterrupt:
        normal = True
        if session:
            session.close(normal_stop=True)
            atomic_bytes(session.output/'session.json', json_bytes(session.status()), replace=False)
            return int(bool(session.error or any(r['session_status']=='failed' for r in session.gate.records)))
        return 0
    except BaseException as exc:
        if session:
            session.fail(exc)
        raise
    finally:
        failures = []
        for action in ((lambda: session.close(normal_stop=normal)) if session else None,
                       preview.close if preview else None,
                       cap.release if cap and session is None else None):
            if action:
                try:
                    action()
                except Exception as exc:
                    failures.append(exc)
        if failures and sys.exc_info()[0] is None:
            raise failures[0]


def main(argv=None):
    previous = signal.getsignal(signal.SIGTERM)
    def terminate(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, terminate)
    try:
        args = parse_args(argv)
        return run(args)
    except Exception as exc:
        print('VRecorder Full RPi failed: '+str(exc), file=sys.stderr, flush=True)
        if 'args' in locals() and args.debug:
            traceback.print_exc()
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == '__main__':
    raise SystemExit(main())
