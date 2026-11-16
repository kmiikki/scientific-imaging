"""FFmpeg is the sole stream owner. This module never opens a camera."""
from decimal import Decimal, InvalidOperation
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from .config import INPUT_FORMATS


def command(camera, mode, output, duration=None):
    w, h, fmt, fps = mode
    argv = ['ffmpeg', '-hide_banner', '-n', '-nostats', '-loglevel', 'info',
            '-progress', 'pipe:1', '-copyts', '-start_at_zero',
            '-f', 'v4l2', '-timestamps', 'default', '-input_format', INPUT_FORMATS[fmt],
            '-video_size', f'{w}x{h}', '-framerate', str(fps), '-i', camera['device'],
            '-map', '0:v:0', '-an', '-c:v', 'ffv1', '-level', '3',
            '-fps_mode', 'passthrough', '-enc_time_base', '1:1000000']
    if duration is not None:
        argv += ['-t', str(duration)]
    return argv + ['-f', 'matroska', str(output)]


def finalize(process, *, timeout=10):
    """Request trailer writing, then bounded SIGTERM/SIGKILL escalation."""
    if process.poll() is not None:
        return False
    forced = False
    try:
        process.stdin.write('q\n')
        process.stdin.flush()
    except (BrokenPipeError, OSError):
        pass
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        forced = True
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
    return forced


def record(argv, report, verify, stop, *, startup_timeout=15, stall_timeout=15, finalize_timeout=10):
    # Own process group: a terminal Ctrl+C must reach Python first, allowing
    # FFmpeg to receive q and write its container trailer instead of dying.
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True)
    progress = {'frame': 0, 'last_frame_at': time.monotonic()}
    lock = threading.Lock()
    def read_progress():
        for line in process.stdout:
            key, _, value = line.strip().partition('=')
            if key == 'frame':
                try:
                    frame = int(value)
                except ValueError:
                    continue
                with lock:
                    if frame > progress['frame']:
                        progress.update(frame=frame, last_frame_at=time.monotonic())
    def read_log():
        for line in process.stderr:
            report('FFmpeg: ' + line.rstrip())
    readers = [threading.Thread(target=read_progress, daemon=True),
               threading.Thread(target=read_log, daemon=True)]
    for reader in readers:
        reader.start()
    begun = time.monotonic()
    observed = None
    reason = 'completed'
    error = None
    forced = False
    try:
        while process.poll() is None:
            if stop.is_set():
                reason = 'user-stop'
                break
            with lock:
                frame, last = progress['frame'], progress['last_frame_at']
            if frame and observed is None:
                observed = verify()
                report('Recording mode and controls verified. Enter/Q + Enter or Ctrl+C stops recording.')
            if not frame and time.monotonic() - begun > startup_timeout:
                raise RuntimeError('No recorded frames before startup timeout')
            if frame and time.monotonic() - last > stall_timeout:
                raise RuntimeError('Capture stopped delivering recorded frames')
            stop.wait(.05)
        # Fast finite files can finish before the next polling iteration.
        readers[0].join(timeout=1)
        if observed is None and progress['frame']:
            observed = verify()
    except Exception as exc:
        error = str(exc)
        reason = 'failed'
    finally:
        forced = finalize(process, timeout=finalize_timeout)
        for reader in readers:
            reader.join(timeout=3)
        for pipe in (process.stdin, process.stdout, process.stderr):
            pipe.close()
    if forced:
        error = error or 'FFmpeg required forced termination; trailer is not guaranteed'
    if process.returncode != 0:
        error = error or f'FFmpeg exited with status {process.returncode}'
    if progress['frame'] == 0:
        error = error or 'No video frames were recorded'
    return {'stop_reason': reason, 'ffmpeg_returncode': process.returncode,
            'forced_termination': forced, 'reported_frames': progress['frame'],
            'observed': observed, 'error': error}


def pts_rows(lines):
    """FFV1 has one video packet per frame and no frame reordering."""
    first = previous = None
    for line in lines:
        raw = line.strip()
        if not raw:
            continue
        try:
            stamp = Decimal(raw)
        except InvalidOperation:
            raise ValueError(f'Invalid/missing recorded packet PTS: {raw!r}') from None
        if not stamp.is_finite() or (previous is not None and stamp < previous):
            raise ValueError('Recorded packet PTS is non-finite or decreasing')
        if first is None:
            first = stamp
        previous = stamp
        yield (stamp - first) * 1000


def extract_pts(video, sidecar, *, probe_timeout=120):
    """Probe FINALIZED FFV1/MKV, not the camera. Bounded, disk-backed output."""
    argv = ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_packets',
            '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', str(video)]
    # Write a temp sidecar then publish: a probe/validation failure never leaves
    # a partial table looking like a complete set of timestamps.
    with tempfile.TemporaryFile(mode='w+t') as data, tempfile.TemporaryFile(mode='w+t') as errors:
        subprocess.run(argv, stdout=data, stderr=errors, text=True, check=True, timeout=probe_timeout)
        data.seek(0)
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=sidecar.parent,
                                         prefix='.pts-', delete=False) as out:
            temporary = Path(out.name)
            out.write('# timecode format v2\n')
            count = 0
            last_ms = Decimal(0)
            try:
                for last_ms in pts_rows(data):
                    out.write(f'{last_ms:.6f}\n')
                    count += 1
            except Exception:
                temporary.unlink(missing_ok=True)
                raise
        try:
            if not count:
                raise ValueError('Video has no timestamped packets')
            temporary.replace(sidecar)
        finally:
            temporary.unlink(missing_ok=True)
    return {'frames': count, 'first_to_last_ms': float(last_ms),
            'source': 'ffprobe-finalized-ffv1-video-packet-pts', 'units': 'ms',
            'origin': 'first-recorded-video-packet', 'time_base_note': 'Matroska timestamps may be quantized to 1 ms',
            'sensor_exposure_start': False}
