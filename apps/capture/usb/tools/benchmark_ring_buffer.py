#!/usr/bin/env python3
"""Camera-free buffer/FFV1 experiment; never selects a production backend.

The FIFO uses the actual Full BudgetQueue with a raw-frame byte-weight adapter.
The common semaphore limits TOTAL frames (queued + held) for equal byte budgets.
throughput: a pausable synthetic producer waits; fail: saturation fails explicitly.
Rawvideo FFmpeg input creates CFR PTS: this is not the Full packet/storage path.
"""
import argparse
from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import resource
import shutil
import subprocess
import sys
import tempfile
import threading
import time

USB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(USB))
import numpy as np
from vrecorder.ring_buffer_prototype import FrameRing
from vrecorder.session import BudgetQueue, read_exact


class OwnedFrame:
    def __init__(self, pixels, metadata):
        self.pixels, self.metadata = pixels, metadata

    def __len__(self):
        return self.pixels.nbytes

    def release(self):
        self.pixels = self.metadata = None


def intervals(values):
    if len(values) < 2:
        return None
    a = np.diff(np.asarray(values, dtype=np.float64)) / 1e6
    return dict(min_ms=float(a.min()), median_ms=float(np.median(a)),
                p95_ms=float(np.percentile(a, 95)), max_ms=float(a.max()))


def worker(a):
    shape = (a.height, a.width, 3)
    size = int(np.prod(shape))
    budget = int(a.max_mib * 1024**2)
    if a.slots * size > budget:
        raise ValueError('slots * frame_bytes exceeds the byte budget')
    before = time.perf_counter()
    q = (FrameRing(shape, a.slots, max_bytes=budget) if a.backend == 'ring'
         else BudgetQueue(max_bytes=a.slots * size, max_packets=a.slots))
    setup_s = time.perf_counter() - before
    # One borrowed source, spatially nontrivial, reused between requests.
    source = np.random.default_rng(12345).integers(0, 256, shape, dtype=np.uint8)
    base_hash = hashlib.sha256(memoryview(source)).hexdigest()
    credits = threading.BoundedSemaphore(a.slots)
    failed = threading.Event()
    errors, offered, accepted, consumed, received_at, completed_at = [], [], [], [], [], []
    put_ns, wait_ns, saturations, allocation_copies = 0, 0, 0, 0
    proc = None
    with tempfile.TemporaryDirectory(prefix='vrecorder-ring-', dir=a.tmp_root) as tmp:
        tmp = Path(tmp)
        movie = tmp / 'test.mkv'
        log = (tmp / 'encoder.log').open('wb')
        if a.mode == 'record':
            estimate = size * a.frames * 2 + 32 * 1024**2
            if estimate > min(512 * 1024**2, shutil.disk_usage(tmp).free // 2):
                raise ValueError('estimated video exceeds 512 MiB or half the free temporary capacity; reduce --frames/size')
            cmd = [a.ffmpeg, '-hide_banner', '-nostdin', '-n', '-v', 'error',
                   '-f', 'rawvideo', '-pixel_format', 'bgr24', '-video_size', f'{a.width}x{a.height}',
                   '-framerate', str(a.fps), '-i', 'pipe:0', '-an', '-c:v', 'ffv1', '-level', '3',
                   '-pix_fmt', 'bgr0', '-threads', str(a.encoder_threads), '-fps_mode', 'passthrough',
                   '-enc_time_base', '1:1000000', '-live', '1', '-cluster_size_limit', '1048576',
                   '-cluster_time_limit', '1000', '-f', 'matroska', str(movie)]
        else:
            cmd = None

        def consume():
            try:
                while (item := q.get()) is not None:
                    try:
                        pixels, meta = item.pixels, item.metadata
                        flat = pixels.reshape(-1)
                        if int.from_bytes(memoryview(flat[:8]), 'little') != meta['source_sequence']:
                            raise ValueError('frame identity/pixel mismatch')
                        if a.consumer_ms:
                            failed.wait(a.consumer_ms / 1000)
                        if proc:
                            data = memoryview(pixels).cast('B')
                            while data:
                                n = os.write(proc.stdin.fileno(), data)
                                if n <= 0:
                                    raise BrokenPipeError('zero-length encoder write')
                                data = data[n:]  # view, not a bytes slice/copy
                        consumed.append(meta)
                        completed_at.append(time.monotonic_ns())
                    finally:
                        del pixels
                        item.release()  # pipe has copied all bytes before reuse
                        credits.release()
            except BaseException as exc:
                errors.append('consumer: ' + repr(exc))
                failed.set()
                q.close()
            finally:
                if proc:
                    proc.stdin.close()

        cpu0 = time.process_time()
        start = time.perf_counter()
        try:
            if cmd:
                proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=log,
                                        stdout=subprocess.DEVNULL, bufsize=0)
            thread = threading.Thread(target=consume, daemon=True)
            thread.start()
            schedule = time.monotonic()
            try:
                for i in range(a.frames):
                    if a.paced:
                        failed.wait(max(0, schedule + i / a.fps - time.monotonic()))
                    if failed.is_set():
                        break
                    seq = i + (i // a.source_gap_every if a.source_gap_every else 0)
                    offered.append(seq)
                    t = time.perf_counter_ns()
                    if not credits.acquire(blocking=False):
                        saturations += 1
                        if a.policy == 'fail':
                            raise BufferError('total frame budget exhausted; recording failed, no silent drops')
                        if not credits.acquire(timeout=10):
                            raise TimeoutError('synthetic producer waiting for consumer >10 s')
                    wait_ns += time.perf_counter_ns() - t
                    if failed.is_set():
                        credits.release()
                        break
                    try:
                        pixels = source.copy() if a.source == 'owned' else source
                        allocation_copies += int(a.source == 'owned')
                        pixels.reshape(-1)[:8] = np.frombuffer(seq.to_bytes(8, 'little'), np.uint8)
                        observed = time.monotonic_ns()
                        meta = dict(owner_index=i, source_sequence=seq, pts=round(seq * 1e9 / a.fps),
                                    dts=round(seq * 1e9 / a.fps), duration=round(1e9 / a.fps),
                                    time_base=[1, 1000000000], sensor_timestamp_ns=None,
                                    observed_monotonic_ns=observed)
                        t = time.perf_counter_ns()
                        if a.backend == 'ring':
                            q.put(pixels, meta)
                        else:
                            owned = pixels.copy() if a.source == 'borrowed' else pixels
                            allocation_copies += int(a.source == 'borrowed')
                            q.put(OwnedFrame(owned, deepcopy(meta)))
                            del owned
                        put_ns += time.perf_counter_ns() - t
                        accepted.append(meta)
                        received_at.append(observed)
                    except BaseException:
                        credits.release()
                        raise
                    finally:
                        del pixels
            except BaseException as exc:
                errors.append('producer: ' + repr(exc))
            finally:
                q.close()
            thread.join(15)
            if thread.is_alive():
                failed.set()
                if proc:
                    proc.kill()
                thread.join(2)
                raise TimeoutError('consumer did not stop')
            if proc:
                try:
                    rc = proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise TimeoutError('encoder flush timeout')
                if rc:
                    errors.append(f'encoder exited {rc}')
        finally:
            if proc and proc.poll() is None:
                proc.kill()
                proc.wait()
            log.close()
        wall = time.perf_counter() - start
        cpu = time.process_time() - cpu0
        usage = resource.getrusage(resource.RUSAGE_SELF)
        child = resource.getrusage(resource.RUSAGE_CHILDREN)
        # These metrics intentionally stop BEFORE ffprobe/full-decode validation.
        metrics = dict(wall_s=wall, python_cpu_s=cpu, python_cpu_percent=100 * cpu / wall,
                       encoder_cpu_s=child.ru_utime + child.ru_stime,
                       total_cpu_percent=100 * (cpu + child.ru_utime + child.ru_stime) / wall,
                       python_peak_rss_kib=usage.ru_maxrss, encoder_peak_rss_kib=child.ru_maxrss)
        if accepted != consumed:
            errors.append('accepted metadata/order differs from consumed metadata/order')
        verified, pts = 0, []
        if proc and movie.exists() and proc.returncode == 0:
            probe = json.loads(subprocess.check_output([
                a.ffprobe, '-v', 'error', '-select_streams', 'v:0', '-show_frames',
                '-show_entries', 'frame=best_effort_timestamp_time', '-of', 'json', str(movie)], timeout=30))
            pts = [float(f['best_effort_timestamp_time']) for f in probe['frames']]
            decoder = subprocess.Popen([a.ffmpeg, '-v', 'error', '-i', str(movie), '-map', '0:v:0',
                                       '-f', 'rawvideo', '-pix_fmt', 'bgr24', 'pipe:1'], stdout=subprocess.PIPE,
                                      stderr=subprocess.DEVNULL)
            try:
                for meta in consumed:
                    raw = read_exact(decoder.stdout, size)
                    array = np.frombuffer(raw, np.uint8)
                    if (int.from_bytes(memoryview(array[:8]), 'little') != meta['source_sequence']
                            or not np.array_equal(array[8:], source.reshape(-1)[8:])):
                        raise ValueError('decoded frame differs from the original pixels/order')
                    verified += 1
                if decoder.stdout.read(1):
                    raise ValueError('unexpected extra decoded frame')
                if decoder.wait(timeout=10):
                    raise ValueError('decode failed')
            finally:
                decoder.stdout.close()
                if decoder.poll() is None:
                    decoder.kill()
                    decoder.wait()
            if len(pts) != len(consumed) or any(abs(t - i / a.fps) > .00051 for i, t in enumerate(pts)):
                errors.append('encoded frame count/CFR PTS mismatch (>0.51 ms tolerance)')
        elif proc:
            errors.append('no decodable recording')
        if a.mode == 'record' and verified != len(accepted):
            errors.append('recorded/accepted frame count mismatch')
        measured = verified if proc else len(consumed)
        source_gaps = sum(max(0, b - c - 1) for c, b in zip(offered, offered[1:]))
        return dict(backend=a.backend, mode=a.mode, source_model=a.source, policy=a.policy,
                    paced=a.paced, width=a.width, height=a.height, slots=a.slots,
                    max_pixel_bytes=a.slots * size, ring_reserved_bytes=q.nbytes if a.backend == 'ring' else 0,
                    requested_frames=a.frames, offered_frames=len(offered), accepted_frames=len(accepted),
                    consumed_frames=len(consumed), verified_recorded_frames=verified if proc else None,
                    source_sequence_gaps=source_gaps, source_gap_provenance='synthetic, not a camera measurement',
                    rejected_offers=len(offered) - len(accepted), unattempted=a.frames - len(offered),
                    missing_accepted_frames=len(accepted) - len(consumed), order_and_metadata_ok=accepted == consumed,
                    status='FAIL' if errors else 'PASS', errors=errors, achieved_wall_fps=measured / wall,
                    encoded_pts_rate_fps=(len(pts)-1)/(pts[-1]-pts[0]) if len(pts)>1 else None,
                    source_pts_intervals=intervals([m['pts'] for m in accepted]),
                    host_delivery_intervals=intervals(received_at), consumer_intervals=intervals(completed_at),
                    encoded_pts_intervals=intervals([p * 1e9 for p in pts]),
                    saturation_events=saturations, producer_budget_wait_ms=wait_ns / 1e6,
                    buffer_put_total_ms=put_ns / 1e6, buffer_setup_ms=setup_s * 1000,
                    queue_peak_frames=q.peak_slots if a.backend == 'ring' else q.peak_packets,
                    python_frame_allocations=allocation_copies + (1 if a.backend == 'ring' else 0),
                    python_pixel_copy_bytes=(allocation_copies + (len(accepted) if a.backend == 'ring' else 0)) * size,
                    copy_scope='counted explicit NumPy pixel copies only; metadata/native/kernel copies excluded',
                    common_budget_gate='BoundedSemaphore, total queued + held frames; outside production code',
                    workload_sha256=base_hash, encoder_command=cmd,
                    python=sys.version, numpy=np.__version__, **metrics)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--mode', choices=['buffer', 'record'], default='buffer')
    p.add_argument('--source', choices=['borrowed', 'owned'], default='borrowed')
    p.add_argument('--policy', choices=['throughput', 'fail'], default='throughput')
    p.add_argument('--paced', action='store_true')
    p.add_argument('--width', type=int, default=640)
    p.add_argument('--height', type=int, default=480)
    p.add_argument('--frames', type=int, default=300)
    p.add_argument('--fps', type=float, default=60)
    p.add_argument('--slots', type=int, default=8)
    p.add_argument('--max-mib', type=float, default=256)
    p.add_argument('--consumer-ms', type=float, default=0)
    p.add_argument('--source-gap-every', type=int, default=0)
    p.add_argument('--encoder-threads', type=int, default=1)
    p.add_argument('--repeats', type=int, default=3)
    p.add_argument('--tmp-root', type=Path, default=Path('/tmp'))
    p.add_argument('--ffmpeg', default=shutil.which('ffmpeg'))
    p.add_argument('--ffprobe', default=shutil.which('ffprobe'))
    p.add_argument('--output', type=Path)
    p.add_argument('--backend', choices=['fifo', 'ring'], help=argparse.SUPPRESS)
    a = p.parse_args()
    import math
    if (min(a.width, a.height, a.slots, a.frames, a.encoder_threads, a.repeats) <= 0
            or a.frames > 20000 or a.slots > 64 or not 1 <= a.fps <= 10000
            or not 0 < a.max_mib <= 512 or not math.isfinite(a.consumer_ms) or a.consumer_ms < 0
            or a.source_gap_every < 0 or (a.paced and a.frames/a.fps > 90)
            or a.width*a.height*3 < 8):
        p.error('invalid/budget-exceeding workload (frames<=20000, pixel budget<=512 MiB, paced duration<=90 s)')
    if a.mode == 'record' and (a.source_gap_every or not a.ffmpeg or not a.ffprobe):
        p.error('record requires ffmpeg/ffprobe and CFR source (no source gaps)')
    if a.backend:
        print(json.dumps(worker(a)))
        return
    argv = sys.argv[1:]
    # Worker stdout is the protocol; --output is used only by the parent.
    results = []
    for trial in range(a.repeats):
        for backend in (['fifo', 'ring'] if trial % 2 == 0 else ['ring', 'fifo']):
            child = subprocess.run([sys.executable, '-B', str(Path(__file__).resolve()),
                                    *argv, '--backend', backend], text=True, capture_output=True, timeout=120)
            if child.returncode:
                raise RuntimeError(child.stderr or child.stdout)
            result = json.loads(child.stdout)
            result['trial'] = trial + 1
            results.append(result)
    doc = dict(schema=1, scope='synthetic raw frames, actual Full BudgetQueue adapter; not production capture',
               ffmpeg_version=subprocess.check_output([a.ffmpeg, '-version'], text=True).splitlines()[0]
                              if a.mode == 'record' else None, results=results)
    if a.output:
        with a.output.open('x') as f:
            json.dump(doc, f, indent=2)
    for r in results:
        print(f"{r['backend']} #{r['trial']} {r['status']} {r['achieved_wall_fps']:.1f} wall FPS; "
              f"accepted={r['accepted_frames']} consumed={r['consumed_frames']} "
              f"peakRSS={r['python_peak_rss_kib']/1024:.1f} MiB saturated={r['saturation_events']}")
    if any(r['status'] != 'PASS' for r in results):
        sys.exit(1)


if __name__ == '__main__':
    main()
