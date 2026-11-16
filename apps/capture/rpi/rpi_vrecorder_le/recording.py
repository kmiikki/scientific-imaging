"""One-request Picamera2 frames to sensor-timed, lossless FFV1/MKV clips."""
from copy import deepcopy
from contextlib import contextmanager
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path
import json
import math
import os
import re
import sys
import threading

from capture_common.files import atomic_bytes, json_bytes
from vrecorder.le import decode_diagnostics, probe_stream, sha256, write_pts
from vrecorder.le_spatial import RecordingSpatial
from vrecorder.le_startup import Stability, clock_sample


def seconds(value):
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError('Duration must be positive finite seconds')
    result = float(value)
    if not math.isfinite(result) or result <= 0:
        raise ValueError('Duration must be positive finite seconds')
    return result


def jsonable(value):
    return json.loads(json.dumps(value, default=str, allow_nan=False))


def sensor_time(metadata, previous=None):
    stamp = metadata.get('SensorTimestamp')
    if isinstance(stamp, bool) or not isinstance(stamp, int) or stamp <= 0:
        raise ValueError('Fresh integer SensorTimestamp is required for recording PTS')
    if previous is not None and stamp <= previous:
        raise ValueError('SensorTimestamp did not increase; stale frame rejected')
    return stamp


class CaptureHealth:
    """Serialize the reader's first fault with the clip's completion marker."""
    def __init__(self):
        self.lock = threading.Lock()
        self.error = None

    def fail(self, exc):
        with self.lock:
            if self.error is None:
                self.error = exc

    def check(self):
        if self.error is not None:
            raise self.error

    @contextmanager
    def publication(self):
        with self.lock:
            self.check()
            yield


class Recorder:
    """One open Picamera2 owner; only finalized clips enter the public directory."""
    def __init__(self, cap, camera, mode, resolution, fps, output, *, roi_file=None,
                 recording_mode='fov', requested_iso=None, ffmpeg='ffmpeg', ffprobe='ffprobe',
                 config_sources=()):
        self.cap, self.camera, self.mode = cap, deepcopy(camera), jsonable(mode)
        self.resolution, self.fps = tuple(resolution), float(fps)
        self.output = Path(output).expanduser().resolve()
        self.spatial = RecordingSpatial(*resolution, roi_file=roi_file, cwd=Path.cwd(),
                                        recording_mode=recording_mode)
        self.requested_iso = requested_iso
        self.requested_frame_duration_us = round(1_000_000 / self.fps)
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe
        self.config_sources = list(map(str, config_sources))
        self.state, self.result, self.metadata = 'IDLE', None, {}
        self.capture_health = CaptureHealth()
        self.previous_sensor_ns = None
        self.writer = self.stream = self.rows = self.log = None
        self.start_sensor_ns = None
        self.frame_count = self.packet_count = self.app_drop_count = 0

    def set_recording_mode(self, mode):
        if self.state not in ('IDLE', 'COMPLETED_WITH_INTEGRITY_WARNINGS'):
            raise RuntimeError('Recording view can change only while idle')
        self.spatial.set_mode(mode)
        return self.spatial.summary()

    def load_roi(self, path):
        if self.state not in ('IDLE', 'COMPLETED_WITH_INTEGRITY_WARNINGS'):
            raise RuntimeError('ROI can change only while idle')
        candidate = RecordingSpatial(*self.resolution, roi_file=path, cwd=Path.cwd(),
                                     recording_mode=self.spatial.spatial.recording_mode)
        if candidate.selection.data is None:
            raise ValueError('ROI unavailable: ' + (candidate.selection.reason or candidate.selection.status))
        self.spatial = candidate
        return self.spatial.summary()

    def start(self, stem, duration=None):
        if self.state not in ('IDLE', 'COMPLETED_WITH_INTEGRITY_WARNINGS'):
            raise RuntimeError('Recorder is not ready for start')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,120}', stem) or stem in ('.', '..'):
            raise ValueError('Invalid output stem')
        duration = seconds(duration)
        self.output.mkdir(parents=True, exist_ok=True)
        self.paths = {suffix: self.output / f'{stem}.{suffix}'
                      for suffix in ('mkv', 'pts', 'json', 'log', 'timestamps.jsonl')}
        if any(path.exists() for path in self.paths.values()):
            raise FileExistsError('Output identity already exists')
        self.private = self.output / f'.{stem}.pending'
        self.private.mkdir()
        self.stem, self.duration = stem, duration
        self.stability = Stability(self.fps)
        self.ready = False
        self.start_sensor_ns = None
        self.frame_count = self.packet_count = self.app_drop_count = 0
        self.metadata = {
            'application': 'vrecorder-le-rpi.py', 'name': stem, 'backend': 'picamera2',
            'status': 'preparing', 'camera': deepcopy(self.camera),
            'requested_mode': {'sensor': deepcopy(self.mode), 'resolution': list(self.resolution),
                               'fps': self.fps, 'pixel_format': 'RGB888'},
            'actual_configuration': deepcopy(self.cap.actual_configuration),
            'controls_requested': jsonable(self.cap.requested_controls()),
            'requested_iso': self.requested_iso, 'spatial': self.spatial.summary(),
            'requested_frame_duration_us': self.requested_frame_duration_us,
            'config_sources': self.config_sources, 'duration_s': duration,
            'recording_start_requested_utc': datetime.now(timezone.utc).isoformat(),
            'startup': {'criteria': self.stability.criteria,
                        'policy': 'stable sensor and delivery timestamps, then next frame'},
            'timestamp_contract': {
                'capture': 'libcamera SensorTimestamp metadata from the same Picamera2 request',
                'source_units': 'ns', 'container_pts': 'SensorTimestamp relative to first recorded frame',
                'container_time_base_requested': '1/1000000',
                'sensor_exposure_start': False,
                'nominal_fps_is_not_measured_capture_time': True},
        }
        self.log = (self.private/'recording.log').open('x', encoding='utf-8')
        self.state, self.result = 'STARTING', None
        return self.status()

    def _open_writer(self):
        import av
        width, height = ((self.metadata['spatial']['recorded_width'],
                          self.metadata['spatial']['recorded_height']))
        self.writer = av.open(str(self.private/'recording.mkv'), 'w', format='matroska')
        self.stream = self.writer.add_stream('ffv1', rate=Fraction(str(self.fps)))
        self.stream.width, self.stream.height, self.stream.pix_fmt = width, height, 'bgr0'
        self.stream.codec_context.time_base = Fraction(1, 1000000)
        self.stream.codec_context.options = {'level': '3', 'coder': '1', 'context': '1', 'slicecrc': '1'}
        self.rows = (self.private/'timestamps.jsonl').open('x', encoding='utf-8')

    def consume(self, pixels, metadata, snapshot, host_received_ns):
        """Accept one released request's copied pixels and matching metadata."""
        try:
            return self._consume(pixels, metadata, snapshot, host_received_ns)
        except BaseException as exc:
            self.fail(exc)
            raise

    def _consume(self, pixels, metadata, snapshot, host_received_ns):
        stamp = sensor_time(metadata, self.previous_sensor_ns)
        self.previous_sensor_ns = stamp
        if self.state == 'STARTING':
            evidence = self.stability.add(Fraction(stamp, 1_000_000_000), host_received_ns/1e9)
            if evidence is not None:
                self.metadata['startup']['readiness'] = jsonable(evidence)
                self.ready = True
                self.state = 'READY_NEXT_FRAME'
            return False
        if self.state == 'READY_NEXT_FRAME':
            self._open_writer()
            self.start_sensor_ns = stamp
            self.metadata['recording_first_sensor_timestamp_ns'] = stamp
            self.metadata['recording_started_utc'] = datetime.now(timezone.utc).isoformat()
            self.state = 'RECORDING'
        if self.state != 'RECORDING':
            return False
        elapsed_ns = stamp - self.start_sensor_ns
        if self.duration is not None and elapsed_ns >= round(self.duration * 1e9):
            self.stop(reason='duration')
            return False
        bounds = self.metadata['spatial']['crop_bounds']
        if self.metadata['spatial']['recording_mode'] == 'roi':
            x, y, w, h = bounds
            pixels = pixels[y:y+h, x:x+w]
        if pixels.shape != (self.metadata['spatial']['recorded_height'],
                            self.metadata['spatial']['recorded_width'], 3):
            raise ValueError('Recorded frame geometry differs from selected FOV/ROI')
        import av
        frame = av.VideoFrame.from_ndarray(pixels, format='bgr24').reformat(format='bgr0')
        frame.pts, frame.time_base = round(elapsed_ns / 1000), Fraction(1, 1000000)
        for packet in self.stream.encode(frame):
            self.writer.mux(packet)
            self.packet_count += 1
        record = {'frame_index': self.frame_count, 'sensor_timestamp_ns': stamp,
                  'host_received_monotonic_ns': host_received_ns,
                  'requested_pts_us': frame.pts, 'metadata': jsonable(metadata),
                  'requested_controls': jsonable(self.cap.requested_controls()),
                  'requested_iso': self.requested_iso,
                  'reported_exposure_us': metadata.get('ExposureTime'),
                  'reported_frame_duration_us': metadata.get('FrameDuration'),
                  'reported_analogue_gain': metadata.get('AnalogueGain'),
                  'reported_digital_gain': metadata.get('DigitalGain'),
                  'reported_colour_gains': jsonable(metadata.get('ColourGains')),
                  'focus': jsonable(snapshot['af']),
                  'verification': jsonable(snapshot['verification'])}
        self.rows.write(json.dumps(record, allow_nan=False) + '\n')
        self.frame_count += 1
        return True

    def stop(self, *, reason='user-stop'):
        if self.state not in ('STARTING', 'READY_NEXT_FRAME', 'RECORDING'):
            raise RuntimeError('No active recording to stop')
        try:
            self.capture_health.check()
            if self.writer is None:
                self.metadata.update(status='cancelled_before_recording', stop_reason=reason,
                                     publication_performed=False)
                atomic_bytes(self.private/'cancelled.json', json_bytes(jsonable(self.metadata)), replace=False)
                self.log.close(); self.log = None
                self.state, self.result = 'IDLE', deepcopy(self.metadata)
                return self.status()
            self.state = 'FINALIZING'
            for packet in self.stream.encode(None):
                self.writer.mux(packet)
                self.packet_count += 1
            self.writer.close(); self.writer = None
            self.rows.close(); self.rows = None
            candidate = self.private/'recording.mkv'
            stream = probe_stream(candidate, self.ffprobe)
            count = int(stream['nb_read_packets'])
            if count != self.frame_count or count != self.packet_count:
                raise ValueError('Recorded packet count differs from same-request frame records')
            if (stream['width'], stream['height']) != (self.metadata['spatial']['recorded_width'],
                                                      self.metadata['spatial']['recorded_height']):
                raise ValueError('Final FFV1 geometry differs from requested recording view')
            pts_private = self.private / f'{self.stem}.pts'
            timing = write_pts(candidate, pts_private, count, self.ffprobe)
            if timing['duplicate_pts']:
                raise ValueError('Container quantized distinct sensor frames to duplicate PTS')
            diagnostics = decode_diagnostics(candidate, self.private/'decode.log', self.ffmpeg)
            if diagnostics['returncode'] or diagnostics['corruption_diagnostic_detected']:
                raise ValueError('Final FFV1 failed read-only decode; inspect decode.log')
            with pts_private.open(encoding='utf-8') as pts, \
                 (self.private/'timestamps.jsonl').open(encoding='utf-8') as rows:
                next(pts)  # timecode v2 header
                for line, record in zip(pts, rows, strict=True):
                    sensor_elapsed_ms = (json.loads(record)['sensor_timestamp_ns'] - self.start_sensor_ns) / 1e6
                    if abs(float(line) - sensor_elapsed_ms) > 1.001:
                        raise ValueError('Mux PTS diverges from SensorTimestamp by more than 1 ms')
            warnings = ['Reduced integrity coverage: no independent native FFV1 slice-CRC localization']
            if self.app_drop_count:
                warnings.append(f'{self.app_drop_count} camera frames were dropped by the bounded application queue')
            self.metadata.update(status='completed_with_integrity_warnings',
                                 session_status='completed_with_integrity_warnings',
                                 stop_reason=reason, recording_stop_utc=datetime.now(timezone.utc).isoformat(),
                                 packet_count=count, reported_frames=count,
                                 output_stream=jsonable(stream), timing=timing,
                                 pts={**timing, 'frames': count, 'time_base': stream['time_base']},
                                 controls_last_reported=jsonable(self.cap.metadata),
                                 application_queue_drops=self.app_drop_count,
                                 integrity={'status': 'completed_with_integrity_warnings',
                                            'structural_ok': True, 'publication_performed': True,
                                            'read_only_decode': True, 'warnings': warnings},
                                 artifacts={key: str(path) for key, path in self.paths.items()},
                                 final_video_sha256=sha256(candidate), pts_sha256=sha256(pts_private))
            self.log.write('Video finalized; publishing with integrity warnings.\n' + '\n'.join(warnings) + '\n')
            self.log.close(); self.log = None
            published = []
            try:
                for source, destination in ((candidate, self.paths['mkv']),
                                            (pts_private, self.paths['pts']),
                                            (self.private/'timestamps.jsonl', self.paths['timestamps.jsonl']),
                                            (self.private/'recording.log', self.paths['log'])):
                    os.link(source, destination)
                    published.append(destination)
                marker = self.private/'completion-candidate.json'
                atomic_bytes(marker, json_bytes(jsonable(self.metadata)), replace=False)
                with self.capture_health.publication():
                    os.link(marker, self.paths['json'])
            except BaseException:
                for path in reversed(published):
                    path.unlink(missing_ok=True)
                raise
            self.state, self.result = 'COMPLETED_WITH_INTEGRITY_WARNINGS', deepcopy(self.metadata)
            return self.status()
        except BaseException as exc:
            self.fail(exc)
            raise

    def status(self):
        return {'state': self.state, 'frames': self.frame_count, 'packet_count': self.packet_count,
                'result': self.result, 'spatial': self.spatial.summary()}

    def fail(self, exc):
        if self.state not in ('STARTING', 'READY_NEXT_FRAME', 'RECORDING', 'FINALIZING'):
            return
        phase, self.state = self.state, 'FAILED'
        self.metadata.update(status='failed', session_status='failed',
                             integrity={'status': 'failed', 'publication_performed': False},
                             publication_performed=False, failure_phase=phase,
                             error=str(exc), error_type=type(exc).__name__,
                             failure_utc=datetime.now(timezone.utc).isoformat(),
                             frames=self.frame_count, packet_count=self.packet_count)
        self.result = self.metadata
        try:
            atomic_bytes(self.private/'failure.json', json_bytes(jsonable(self.metadata)), replace=False)
        except Exception as reporting_error:
            print(f'Could not write failure.json: {reporting_error}; original error: {exc}', file=sys.stderr)

    def close(self):
        self.fail(RuntimeError('Recorder closed without an explicit stop'))
        errors = []
        for name in ('rows', 'writer', 'log'):
            handle = getattr(self, name)
            setattr(self, name, None)
            if handle is not None:
                try:
                    handle.close()
                except Exception as exc:
                    errors.append(exc)
        self.stream = None
        if errors:
            raise errors[0]
