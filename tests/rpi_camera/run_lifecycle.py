#!/usr/bin/env python3
"""Exercise physical Raspberry Pi camera ownership and record resource counts."""
import argparse
import csv
import gc
import json
from pathlib import Path
import statistics
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'apps/capture/rpi/rpi_timelapse'))


def validate(pixels, expected):
    if (pixels.shape[1], pixels.shape[0]) != expected or pixels.ndim != 3 or pixels.shape[2] != 3:
        raise RuntimeError(f'unexpected image shape: {pixels.shape}')


def raw_cycle(index, size, fps, measure_frames):
    from picamera2 import Picamera2

    camera = Picamera2(index)
    started = False
    source = []
    enough = threading.Event()

    def collect(request):
        if len(source) < measure_frames:
            metadata = request.get_metadata()
            if metadata.get('SensorTimestamp') is not None:
                source.append((metadata['SensorTimestamp'], metadata.get('FrameDuration')))
            if len(source) == measure_frames:
                enough.set()

    try:
        controls = {'FrameRate': fps} if fps is not None else {}
        camera.configure(camera.create_video_configuration(main={'size': size, 'format': 'RGB888'},
                                                            controls=controls))
        if measure_frames:
            camera.post_callback = collect
        camera.start()
        started = True
        with camera.captured_request() as request:
            validate(request.make_array('main'), size)
            timestamp = request.get_metadata().get('SensorTimestamp')
            if not isinstance(timestamp, int) or timestamp <= 0:
                raise RuntimeError('invalid same-request sensor timestamp')
        if measure_frames and not enough.wait(30):
            raise RuntimeError('timed out sampling the camera source frame rate')
    finally:
        try:
            if started:
                camera.stop()
        finally:
            camera.post_callback = None
            camera.close()
    if source:
        durations = [duration for _, duration in source if duration]
        print(json.dumps({'configured_source_fps': fps,
                          'observed_source_fps': (len(source) - 1) * 1e9 / (source[-1][0] - source[0][0]),
                          'median_frame_duration_us': statistics.median(durations) if durations else None,
                          'source_frames': len(source)}), flush=True)


def still_cycle(index, size, fps):
    from deps import still

    camera = still.rc._select_camera(still.rc.camera_rpi.discover_cameras(index=index), index=index)
    cap = still.StillCapture(camera, fps=fps)
    try:
        options = ['--camera', str(index), '--resolution', f'{size[0]}x{size[1]}', '--no-preview']
        if fps is not None:
            options += ['--fps', str(fps)]
        parsed = still.parse_args(options)
        config = still.settings_for(parsed, camera, cap.modes)
        cap.configure(config['mode'], config['resolution'], config['settings'])
        cap.start()
        pixels, record, _ = cap.capture_still()
        validate(pixels, size)
        if not record['frame_metadata'].get('SensorTimestamp'):
            raise RuntimeError('missing same-request sensor timestamp')
    finally:
        cap.release()


def resources():
    status = {}
    for line in Path('/proc/self/status').read_text().splitlines():
        key, _, value = line.partition(':')
        if key in ('VmRSS', 'Threads'):
            status[key] = int(value.split()[0])
    fds = len(list(Path('/proc/self/fd').iterdir())) - 1  # Exclude the directory descriptor.
    return status.get('VmRSS'), fds, status.get('Threads')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path, help='new lifecycle CSV log')
    parser.add_argument('--camera', type=int, default=0)
    parser.add_argument('--cycles', type=int, default=5)
    parser.add_argument('--backend', choices=('picamera2', 'still'), default='picamera2')
    parser.add_argument('--fps', type=float)
    parser.add_argument('--source-frames', type=int, default=0, help='sample consecutive source frames in the first Picamera2 cycle')
    parser.add_argument('--check-gc', action='store_true',
                        help='record one additional resource observation after cyclic garbage collection')
    args = parser.parse_args()
    if args.cycles < 1:
        parser.error('--cycles must be positive')
    if args.source_frames and (args.source_frames < 2 or args.backend != 'picamera2'):
        parser.error('--source-frames needs at least two frames and the picamera2 backend')
    with args.output.open('x', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(('cycle', 'capture_elapsed_s', 'rss_kib', 'fds', 'threads', 'status'))
        writer.writerow((0, '', *resources(), 'BASELINE'))
        for cycle in range(1, args.cycles + 1):
            start = time.monotonic()
            try:
                if args.backend == 'picamera2':
                    raw_cycle(args.camera, (640, 480), args.fps, args.source_frames if cycle == 1 else 0)
                else:
                    still_cycle(args.camera, (640, 480), args.fps)
            except Exception:
                writer.writerow((cycle, time.monotonic() - start, *resources(), 'FAILED'))
                raise
            writer.writerow((cycle, time.monotonic() - start, *resources(), 'OK'))
            stream.flush()
        if args.check_gc:
            gc.collect()
            writer.writerow((args.cycles, '', *resources(), 'AFTER_GC'))
    print(f'{args.cycles} {args.backend} cycles completed')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
