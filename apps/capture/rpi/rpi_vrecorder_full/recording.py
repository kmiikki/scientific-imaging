"""Raw CSI frames behind the existing Full RecordGate/MKV finalization seam."""
from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time

import numpy as np

from capture_common.files import atomic_bytes, json_bytes
from vrecorder.session import BudgetQueue, RecordGate, FRAME
from vrecorder.le_spatial import RecordingSpatial
from vrecorder.readiness import Readiness
from rpi_vrecorder_le.recording import sensor_time, jsonable

META = struct.Struct('<I')


def pack_frame(pixels, metadata, owner_index, observed_ns, fps):
    stamp = sensor_time(metadata)
    if pixels.dtype != np.uint8 or pixels.ndim != 3 or pixels.shape[2] != 3:
        raise ValueError('uint8 BGR frame required')
    meta = json.dumps(dict(owner_index=owner_index, metadata=jsonable(metadata),
                           host_received_monotonic_ns=observed_ns), allow_nan=False).encode()
    if len(meta) > 65536:
        raise ValueError('frame metadata exceeds 64 KiB')
    payload = META.pack(len(meta)) + meta + pixels.tobytes(order='C')
    frame = (len(payload), 1, stamp, stamp, round(1e9/fps))
    return FRAME.pack(*frame) + payload, frame


class FrameWorker:
    """One FIFO consumer owns all PyAV encoder/container accesses.

    `process=self` implements the existing gate's poll/returncode interface for a
    thread-owned writer; no subprocess PID is claimed. Raw packets own bytes,
    therefore no camera request or borrowed ndarray reaches the encoder thread.
    """
    def __init__(self, path, header, *, spatial=None, fail_after=0, byte_limit=0,
                 max_bytes=64 * 1024**2, max_packets=64, fps=30):
        if fail_after or byte_limit:
            raise ValueError('USB-native fault options are unsupported by the CSI writer')
        self.path = Path(path)
        self.shape = tuple(header)
        self.spatial = spatial
        self.fps = fps
        self.queue = BudgetQueue(max_bytes=max_bytes, max_packets=max_packets)
        self.error = None
        self.returncode = None
        self.process = self
        self.summary = dict(received_frames=0, encoded_packets=0, source_sequence_available=False,
                            missing_sensor_frames=None, sensor_gap_observations=0,
                            sensor_exposure_start=False, timestamp_units='ns')
        self.ledger = self.path.parent / ('.' + self.path.stem + '.sensor.jsonl')
        self.thread = threading.Thread(target=self._encode, name='rpi-full-ffv1', daemon=True)
        self.thread.start()

    def poll(self):
        return self.returncode

    def _encode(self):
        writer = rows = None
        origin = previous = previous_index = None
        try:
            import av
            rows = self.ledger.open('x', encoding='utf-8')
            writer = av.open(str(self.path.with_suffix('.live.mkv')), 'w', format='matroska')
            stream = writer.add_stream('ffv1', rate=Fraction(str(self.fps)))
            w, h = self.shape
            crop = self.spatial['crop_bounds'] if self.spatial and self.spatial['recording_mode'] == 'roi' else None
            stream.width, stream.height = (crop[2], crop[3]) if crop else (w, h)
            stream.pix_fmt = 'bgr0'
            stream.codec_context.time_base = Fraction(1, 1000000)
            stream.codec_context.options = {'level': '3', 'coder': '1', 'context': '1', 'slicecrc': '1'}
            while (raw := self.queue.get()) is not None:
                size, flags, stamp, dts, duration = FRAME.unpack_from(raw)
                length = META.unpack_from(raw, FRAME.size)[0]
                if length > 65536 or len(raw) != FRAME.size + size:
                    raise ValueError('invalid frame envelope')
                meta = json.loads(raw[FRAME.size+META.size:FRAME.size+META.size+length])
                index = meta['owner_index']
                sensor_time(meta['metadata'], previous)
                if stamp != meta['metadata']['SensorTimestamp'] or (previous_index is not None and index != previous_index + 1):
                    raise ValueError('frame identity/timestamp order mismatch')
                if origin is None:
                    origin = stamp
                    self.summary['first_sensor_timestamp_ns'] = stamp
                pixels = np.frombuffer(raw, np.uint8, offset=FRAME.size+META.size+length).reshape(h, w, 3)
                if crop:
                    x, y, cw, ch = crop
                    pixels = pixels[y:y+ch, x:x+cw]
                frame = av.VideoFrame.from_ndarray(pixels, format='bgr24').reformat(format='bgr0')
                frame.pts, frame.time_base = (stamp-origin+500)//1000, Fraction(1, 1000000)
                for packet in stream.encode(frame):
                    writer.mux(packet)
                    self.summary['encoded_packets'] += 1
                record = dict(frame_index=self.summary['received_frames'], requested_pts_us=frame.pts, **meta)
                rows.write(json.dumps(record, allow_nan=False) + '\n')
                if previous is not None:
                    interval = stamp-previous
                    if interval > 1.5 * duration:
                        self.summary['sensor_gap_observations'] += 1
                    self.summary['min_sensor_interval_ns'] = min(interval, self.summary.get('min_sensor_interval_ns', interval))
                    self.summary['max_sensor_interval_ns'] = max(interval, self.summary.get('max_sensor_interval_ns', interval))
                previous, previous_index = stamp, index
                self.summary.update(received_frames=self.summary['received_frames']+1,
                                    last_sensor_timestamp_ns=stamp)
            for packet in stream.encode(None):
                writer.mux(packet)
                self.summary['encoded_packets'] += 1
            if self.summary['encoded_packets'] != self.summary['received_frames']:
                raise ValueError('encoded packet count differs from received frames')
        except BaseException as exc:
            self.error = self.error or str(exc) or type(exc).__name__
            self.queue.close(abort=True)
        finally:
            for resource in (writer, rows):
                if resource is not None:
                    try:
                        resource.close()
                    except Exception as exc:
                        self.error = self.error or str(exc) or type(exc).__name__
            self.returncode = 1 if self.error else 0

    def finish(self, abort=False):
        if abort:
            self.error = self.error or 'recording aborted'
        self.queue.close(abort=abort)
        self.thread.join(120)
        if self.thread.is_alive():
            raise TimeoutError('FFV1 worker did not finish; recording cannot be published')
        if not self.error:
            try:
                self._verify_timestamps()
                n = self.summary['received_frames']
                span = self.summary['last_sensor_timestamp_ns'] - self.summary['first_sensor_timestamp_ns']
                self.summary['measured_sensor_fps'] = (n-1)*1e9/span if span else None
                with self.ledger.open('rb') as source:
                    self.summary['sensor_ledger_sha256'] = hashlib.file_digest(source, 'sha256').hexdigest()
                self.summary['sensor_ledger'] = self.ledger.name
            except Exception as exc:
                self.error = str(exc) or type(exc).__name__
                self.returncode = 1
        return self.error

    def _verify_timestamps(self):
        pts = self.path.with_suffix('.sensor-verify.pts')
        with pts.open('x') as rows:
            subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_packets',
                            '-show_entries', 'packet=pts_time', '-of', 'csv=p=0',
                            str(self.path.with_suffix('.live.mkv'))], stdout=rows, check=True, timeout=60)
        import itertools
        from decimal import Decimal
        with pts.open() as values, self.ledger.open() as records:
            for a, b in itertools.zip_longest(values, records):
                if a is None or b is None:
                    raise ValueError('sensor ledger/encoded packet count mismatch')
                expected = Decimal(json.loads(b)['requested_pts_us']) / 1000000
                if abs(Decimal(a.strip()) - expected) > Decimal('.000501'):
                    raise ValueError('encoded PTS differs from original sensor-relative time')
        pts.unlink()


class CaptureSession:
    def __init__(self, cap, camera, mode, resolution, fps, output, *, roi=None,
                 view='fov', queue_bytes=64*1024**2, queue_packets=64):
        self.cap, self.resolution, self.fps = cap, tuple(resolution), float(fps)
        self.output = Path(output)
        if resolution[0]*resolution[1]*3 + 65536 + FRAME.size + META.size > queue_bytes:
            raise ValueError('one frame + metadata exceeds FIFO byte budget; choose smaller resolution or larger --queue-mib')
        self.spatial = RecordingSpatial(*resolution, roi_file=roi, recording_mode=view)
        self.output.mkdir(parents=True, exist_ok=False)
        probe = self.output/'.publication-probe'
        link = self.output/'.publication-link'
        try:
            probe.write_bytes(b'')
            os.link(probe, link)
        finally:
            link.unlink(missing_ok=True)
            probe.unlink(missing_ok=True)
        self.events = (self.output/'events.jsonl').open('x')
        self.event_lock = threading.Lock()
        self.stop_reader = threading.Event()
        self.stop_due = threading.Event()
        self.closed = False
        self.error = None
        self.latest = None
        self.latest_lock = threading.Lock()
        self.reader = None
        self.index = 0
        self.previous = None
        self.duration = None
        self.queue_bytes, self.queue_packets = queue_bytes, queue_packets
        self.gate = RecordGate(self.output, self.event)
        self.gate.fps = self.fps
        self.gate.analysis = False  # Core verification still includes CRC, payloads and sensor PTS.
        self.gate.header = self.resolution
        self.gate.worker_factory = self.make_worker
        self.gate.crc_checker = [sys.executable, str(Path(__file__).with_name('crc.py'))]
        self.gate.spatial_snapshot = self.spatial.summary
        self.gate.readiness = Readiness()
        self.gate.source_alive = lambda: bool(self.reader and self.reader.is_alive() and not self.error and not self.stop_reader.is_set())
        self.gate.context = dict(camera=jsonable(camera), sensor_mode=jsonable(mode),
                                 actual_configuration=jsonable(cap.actual_configuration),
                                 controls_requested=jsonable(cap.requested_controls()),
                                 timestamp_provenance='SensorTimestamp from the same released Picamera2 request, ns; exposure start not asserted',
                                 python=sys.executable)
        self.gate.opened()

    def event(self, kind, **detail):
        with self.event_lock:
            self.events.write(json.dumps(dict(kind=kind, monotonic_ns=time.monotonic_ns(), **detail), default=str) + '\n')
            self.events.flush()

    def make_worker(self, path, header, **kwargs):
        worker = FrameWorker(path, header, max_bytes=self.queue_bytes, max_packets=self.queue_packets, fps=self.fps, **kwargs)
        self.gate.active[1]['rpi_capture'] = worker.summary
        return worker

    def open(self):
        if self.closed or self.reader is not None:
            raise RuntimeError('capture session is already open or closed')
        self.gate.readiness.capture_started()
        self.reader = threading.Thread(target=self._read, name='rpi-full-camera', daemon=True)
        self.reader.start()

    def _read(self):
        try:
            while not self.stop_reader.is_set():
                ok, pixels = self.cap.read(record_preview=False)
                if not ok:
                    raise RuntimeError('camera returned no frame')
                metadata = deepcopy(self.cap.metadata)
                observed = time.monotonic_ns()
                stamp = sensor_time(metadata, self.previous)
                self.previous = stamp
                self.index += 1
                with self.latest_lock:
                    self.latest = (self.index, pixels)
                with self.gate.lock:
                    self.gate.readiness.frame_received()
                    self.gate.check()
                    if self.gate.state in ('ARMING', 'RECORDING') and not self.stop_due.is_set():
                        doc = self.gate.active[1]
                        if self.duration is not None and self.gate.state == 'RECORDING' and stamp-doc['first_owner_pts'] >= round(self.duration*1e9):
                            self.stop_due.set()
                            self.gate.count += 1
                            continue
                        raw, frame = pack_frame(pixels, metadata, self.index, observed, self.fps)
                        self.gate.packet(raw, frame, observed)
                    else:
                        # Full's owner index also counts setup/preview frames.
                        self.gate.count += 1
        except BaseException as exc:
            if not self.stop_reader.is_set():
                self.fail(exc)

    def fail(self, exc):
        with self.gate.lock:
            self.error = self.error or str(exc) or type(exc).__name__
            self.gate.source_failed(self.error)
        try:
            atomic_bytes(self.output/'session.failure.json', json_bytes(dict(status='failed', error=self.error)), replace=False)
        except OSError:
            pass

    def start(self, stem, duration=None):
        if duration is not None:
            from rpi_vrecorder_le.recording import seconds
            duration = seconds(duration)
        with self.gate.lock:
            if self.error:
                raise RuntimeError(self.error)
            self.stop_due.clear()
            self.gate.start(stem)
            self.duration = duration
            self.gate.active[1].update(application='vrecorder-full-rpi', timestamp_semantics='SensorTimestamp-relative PTS; ns originals in private sensor ledger, encoded microseconds, MKV quantization verified')

    def stop(self):
        result = self.gate.stop()
        self.duration = None
        self.stop_due.clear()
        return result

    def status(self):
        with self.gate.lock:
            return dict(state=self.gate.state, received=self.index, error=self.error or self.gate.owner_error,
                        readiness=self.gate.readiness.summary(), recordings=deepcopy(self.gate.records))

    def close(self, *, normal_stop=False):
        if self.closed:
            return
        self.closed = True
        errors = []
        try:
            if self.gate.active:
                if not normal_stop or self.error:
                    self.fail(self.error or 'session closed without explicit normal stop')
                try:
                    self.gate.stop()
                except RuntimeError:
                    # A failure starts the existing asynchronous finalizer. It
                    # may have completed between fail() and stop(); resources
                    # must still close without replacing the original failure.
                    with self.gate.lock:
                        if self.gate.active is not None or not self.gate.records:
                            raise
        except Exception as exc:
            errors.append(exc)
            self.fail(exc)
        finally:
            self.stop_reader.set()
            for action in (self.cap.picam.cancel_all_and_flush,
                           lambda: self.reader.join(5) if self.reader else None,
                           self.cap.release):
                try:
                    action()
                except Exception as exc:
                    errors.append(exc)
            if self.reader and self.reader.is_alive():
                errors.append(RuntimeError('camera reader did not stop'))
            if self.gate.readiness is not None:
                self.gate.readiness.capture_stopped()
            with self.gate.lock:
                self.gate.transition('FAILED' if self.error or self.gate.owner_error or
                                     any(r['session_status']=='failed' for r in self.gate.records) else 'CLOSED')
            try:
                self.events.close()
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise errors[0]
