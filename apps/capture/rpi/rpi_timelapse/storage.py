"""Timelapse numbering, atomic images and same-request frame records."""
from copy import deepcopy
from datetime import datetime
import csv
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid

from capture_common.files import atomic_bytes, json_bytes
from camera_shared.camera_session import encode_image
from camera_shared.dataset_metadata import (
    portable_config_sources, portable_request_metadata, portable_roi,
)
from camera_shared.image_metadata import capture_metadata, public_camera_identity

SCHEMA_VERSION = '1.1'

IMAGE_COLUMNS = ['ts_iso', 'timestamp', 'time', 'cycle', 'timing_id', 'number',
                 'filename', 'scheduled_s', 'frame_received_s', 'interval_s',
                 'latency_s', 'settings_id', 'status', 'capture_start_s',
                 'lateness_s', 'relative_lateness', 'timing_classification',
                 'lag_trend', 'capture_budget_s', 'latest_start_s']
VALUE_COLUMNS = ['time', 'cycle', 'number', 'settings_id', 'parameter', 'value', 'source']


def preflight(directory, output, force=False):
    """Apply USB timelapse's numbered-file conflict and capacity rules."""
    digits, first = output['digits'], output['first_number']
    if not 1 <= digits <= 6 or not 0 <= first < 10 ** digits:
        raise ValueError('invalid image numbering range')
    if output['format'] not in ('jpg', 'png') or not 1 <= output['jpeg_quality'] <= 100:
        raise ValueError('format must be jpg/png and JPEG quality 1..100')
    for field in ('prefix', 'name'):
        value = output[field]
        if not isinstance(value, str) or '/' in value or '\\' in value or value in ('.', '..'):
            raise ValueError(f'invalid {field}')
    directory = Path(directory)
    if directory.exists() and not directory.is_dir():
        raise ValueError('output base is not a directory')
    if output['datetime_dir'] or not directory.exists() or force:
        return
    pattern = re.compile(re.escape(output['prefix']) + r'(\d+)\.' + re.escape(output['format']) + '$', re.I)
    for path in directory.iterdir():
        match = pattern.fullmatch(path.name)
        if match and first <= int(match[1]) < 10 ** digits:
            raise FileExistsError(f'existing timelapse image: {path}; choose a new directory or --force')


class SessionStore:
    def __init__(self, base, output, settings, camera, cap, sources, requested_iso, *,
                 force=False, software_version=None):
        self.output = deepcopy(output)
        self.force = force
        self.camera_identity = public_camera_identity(camera)
        self.software = 'tlcam-rpi.py' + (f' {software_version}' if software_version else '')
        self.files = {}
        self.first = False
        self.count = 0
        self.pair_count = 0
        self.lock = None
        self.handles = {}
        base = Path(base)
        preflight(base, output, force)
        base.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().astimezone().strftime('%Y%m%d-%H%M%S')
        self.session_id = stamp + '-' + uuid.uuid4().hex[:8]
        suffix = '-' + output['name'] if output['name'] else ''
        self.directory = base
        if output['datetime_dir']:
            for attempt in range(10000):
                candidate = base / (stamp + suffix + (f'-{attempt}' if attempt else ''))
                try:
                    candidate.mkdir()
                except FileExistsError:
                    continue
                self.directory = candidate
                break
            else:
                raise FileExistsError('cannot allocate timelapse directory')
        self.stem = 'tlcam-' + self.session_id + suffix
        self.meta_path = self.directory / (self.stem + '.json')
        try:
            self.lock = (self.directory / '.tlcam.lock').open('a+b')
            import fcntl
            fcntl.flock(self.lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            preflight(self.directory, dict(output, datetime_dir=False), force)
            portable_settings = deepcopy(settings)
            portable_settings['camera']['selector'] = self.camera_identity
            portable_settings['roi'] = portable_roi(portable_settings.get('roi'))
            camera_settings = portable_settings['camera']['settings']
            if 'roi' in camera_settings:
                camera_settings['roi'] = portable_roi(camera_settings['roi'])
            portable_settings.setdefault('output', {})['base_dir'] = '.'
            self.document = {
                'schema_version': SCHEMA_VERSION, 'program': 'tlcam-rpi.py',
                'settings': portable_settings,
                'history': {'settings': [{'settings_id': 1, 'time': None,
                                           'settings': deepcopy(camera_settings)}]},
                'session': {'id': self.session_id, 'state': 'prepared',
                            'created_at': datetime.now().astimezone().isoformat(),
                            'camera_identity': self.camera_identity,
                            'hardware': {'sensor_mode': deepcopy(cap.sensor_mode),
                                         'stream_configuration': deepcopy(cap.actual_configuration)},
                            'config_sources': portable_config_sources(sources, root=self.directory),
                            'output_directory': '.', 'reference_base': 'session_json_parent',
                            'source': 'rpi', 'requested_iso': requested_iso,
                            'files': {}, 'first_image': None}}
            self._json(replace=False)
            detection = settings['detection']
            self.motion_enabled = (not detection['disabled'] and
                                   (detection['enabled'] or any(e['action'] == 'motion' for e in (settings['schedule'] or {}).get('events', []))))
            self.image_columns = ([*IMAGE_COLUMNS[:-1], 'detection_settings_id', 'trigger', IMAGE_COLUMNS[-1]]
                                  if self.motion_enabled else IMAGE_COLUMNS)
            self._csv('images', self.image_columns)
            self._csv('camera-values', VALUE_COLUMNS)
            self._csv('timing', ['cycle', 'timing_id', 'number', 'status', 'diagnostic'])
            if self.motion_enabled:
                self.document['history']['detection'] = [dict(detection_settings_id=1,
                    time=None, algorithm='opencv-difference/1', settings=deepcopy(detection))]
            frames_path = self.directory / (self.stem + '-frames.jsonl')
            self.frames = frames_path.open('x', encoding='utf-8')
            self.document['session']['files']['frames'] = frames_path.name
            self._json()
        except BaseException:
            self.close()
            raise

    def _csv(self, name, columns):
        path = self.directory / (self.stem + '-' + name + '.csv')
        handle = path.open('x', encoding='utf-8', newline='')
        self.handles[name] = handle
        csv.writer(handle).writerow(columns)
        handle.flush()
        self.files[name] = columns
        self.document['session']['files'][name] = path.name

    def _row(self, name, values):
        handle = self.handles[name]
        csv.writer(handle).writerow(values)
        handle.flush()

    def _json(self, *, replace=True):
        atomic_bytes(self.meta_path, json_bytes(self.document), replace=replace)

    def started(self):
        self.document['session'].update(state='running', started_at=datetime.now().astimezone().isoformat())
        self._json()

    def filename(self, number):
        if not 0 <= number < 10 ** self.output['digits']:
            raise ValueError('NUMBER LIMIT')
        return f"{self.output['prefix']}{number:0{self.output['digits']}d}.{self.output['format']}"

    def save(self, number, pixels, record, received_at, frame_received_s,
             timing, attempt, clock, interval, *, basis='application_acquisition_dispatch'):
        """The image and all metadata are from one StillCapture.capture_still call."""
        filename = self.filename(number)
        raw_metadata = portable_request_metadata(record['frame_metadata'])
        white_balance = record.get('white_balance', {})
        metadata = capture_metadata(
            software=self.software, acquired_at=received_at, camera=self.camera_identity,
            actual=raw_metadata, session_id=self.session_id, number=number, cycle=attempt.cycle,
            white_balance_mode=white_balance.get('mode') if white_balance.get('verified') else None,
        )
        image = encode_image(pixels, self.output['format'], self.output['jpeg_quality'],
                             self.output['artist'], metadata=metadata,
                             copyright=self.output.get('copyright', ''))
        atomic_bytes(self.directory / filename, image, replace=self.force)
        elapsed = clock.now()
        latency = timing.image_saved()
        frame = {'number': number, 'filename': filename, 'sha256': hashlib.sha256(image).hexdigest(),
                 'received_at': received_at,
                 'acquired_at': metadata.acquired_at.isoformat() if metadata.acquired_at else None,
                 'acquisition_time_basis': metadata.capture_time_basis,
                 'metadata': raw_metadata,
                 'requested_iso': self.document['session']['requested_iso'],
                 'requested_controls': deepcopy(record['requested_controls']),
                 'reported_exposure_us': raw_metadata.get('ExposureTime'),
                 'reported_analogue_gain': raw_metadata.get('AnalogueGain'),
                 'digital_gain': raw_metadata.get('DigitalGain'),
                 'reported_colour_gains': raw_metadata.get('ColourGains'),
                 'focus': deepcopy(record['af']),
                 'verification': deepcopy(record['verification'])}
        self.frames.write(json.dumps(frame, allow_nan=False, default=str) + '\n')
        self.frames.flush()
        row = dict(ts_iso=timing.start.ts_iso, timestamp=f'{timing.start.timestamp:.6f}',
                   time=f'{timing.start.elapsed_s:.9f}', cycle=attempt.cycle,
                   timing_id=attempt.timing_id, number=number, filename=filename,
                   scheduled_s='' if attempt.scheduled is None else str(attempt.scheduled),
                   frame_received_s=f'{frame_received_s:.9f}', interval_s=str(interval),
                   latency_s=f'{latency:.9f}', settings_id=1, status='OK',
                   capture_start_s=f'{timing.start.elapsed_s:.9f}')
        if self.motion_enabled:
            row.update(detection_settings_id=1, trigger=attempt.trigger)
        diagnostic = {'target_s': None if attempt.scheduled is None else str(attempt.scheduled),
                      'capture_start_s': row['capture_start_s'],
                      'timestamp_basis': basis,
                      'image_completion_s': f'{elapsed:.9f}',
                      'sensor_timestamp_ns': raw_metadata.get('SensorTimestamp'),
                      'reported_exposure_us': raw_metadata.get('ExposureTime'),
                      'frame_duration_us': raw_metadata.get('FrameDuration'),
                      'continued': True}
        if attempt.scheduled is not None:
            classification = self.capture_window.classify(attempt.start, attempt.scheduled, interval)
            diagnostic.update(classification)
            row.update({key: classification.get(key, '') for key in (
                'lateness_s', 'relative_lateness', 'timing_classification',
                'capture_budget_s', 'latest_start_s')})
        else:
            row['timing_classification'] = 'UNSCHEDULED'
        row['lag_trend'] = row['timing_classification']
        diagnostic['latency_s'] = row['latency_s']
        self._row('images', [row.get(key, '') for key in self.image_columns])
        self._row('timing', [attempt.cycle, attempt.timing_id, number, 'OK',
                             json.dumps(diagnostic, sort_keys=True, allow_nan=False)])
        for parameter, value in (
            ('requested_iso', frame['requested_iso']),
            ('requested_exposure_us', record['requested_controls']['ExposureTime']['value']),
            ('ExposureTime', raw_metadata.get('ExposureTime')),
            ('requested_analogue_gain', record['requested_controls']['AnalogueGain']['value']),
            ('AnalogueGain', raw_metadata.get('AnalogueGain')),
            ('DigitalGain', raw_metadata.get('DigitalGain')),
            ('requested_colour_gains', record['requested_controls']['ColourGains']['value']),
            ('ColourGains', raw_metadata.get('ColourGains')),
            ('LensPosition', raw_metadata.get('LensPosition'))):
            value = json.dumps(value, allow_nan=False, default=str) if isinstance(value, (list, tuple, dict)) else value
            self._row('camera-values', [f'{elapsed:.9f}', attempt.cycle, number, 1,
                                        parameter, '' if value is None else value, 'same-request'])
        if not self.first:
            self.first = True
            first_path = self.directory / (self.stem + '-first-image.json')
            atomic_bytes(first_path, json_bytes({'schema_version': SCHEMA_VERSION, 'program': 'tlcam-rpi.py',
                                                 'capture': row, 'frame': frame,
                                                 'camera': self.document['settings']['camera'],
                                                 'roi': self.document['settings']['roi']}))
            self.document['session']['first_image'] = first_path.name
            self._json()
        self.count += 1
        return row

    def detection_pair(self, observation, rule_id):
        """Save Detector.prepare() pixels and matching request metadata."""
        number = self.pair_count + 1
        folder = self.directory / (self.stem + '-motion')
        folder.mkdir(exist_ok=True)
        names, records = [], {}
        for label in ('before', 'after'):
            name = f'{number:06d}-{label}.png'
            raw_metadata = portable_request_metadata(observation.get(f'{label}_metadata'))
            metadata = capture_metadata(
                software=self.software, acquired_at=observation.get(f'{label}_received_at'),
                camera=self.camera_identity, actual=raw_metadata, session_id=self.session_id,
            )
            image = encode_image(observation[label], 'png', 90, self.output['artist'],
                                 metadata=metadata, copyright=self.output.get('copyright', ''))
            names.append((Path(folder.name) / name).as_posix())
            records.update({
                f'{label}_request_metadata': raw_metadata,
                f'{label}_sha256': hashlib.sha256(image).hexdigest(),
            })
            atomic_bytes(folder / name, image)
        if 'motion' not in self.handles:
            self._csv('motion', ['pair', 'rule_id', 'settings_id', 'detection_settings_id',
                                 'before_s', 'after_s', 'score', 'before_file', 'after_file'])
            self._json()
        metadata_name = f'{number:06d}-metadata.json'
        atomic_bytes(folder / metadata_name, json_bytes({
            'pair': number, 'rule_id': rule_id, 'roi': self.document['settings']['roi'],
            'before_file': names[0], 'after_file': names[1], **records}))
        self._row('motion', [number, rule_id, 1, 1,
                             observation['before_s'], observation['after_s'],
                             observation['score'], *names])
        self.pair_count = number

    def event(self, kind, detail, at, cycle):
        if 'events' not in self.handles:
            self._csv('events', ['timestamp', 'time', 'cycle', 'source', 'event', 'old', 'new', 'result', 'detail'])
            self._json()
        result = {'capture_failed': 'ERROR', 'detection_failed': 'ERROR', 'drop': 'MISSED'}.get(kind, 'OK')
        self._row('events', [datetime.now().astimezone().isoformat(timespec='microseconds'),
                             at, cycle, 'runtime', kind, '', '', result, json.dumps(detail, default=str)])

    def finish(self, machine, reason, elapsed):
        normal = reason in ('max_frames', 'duration', 'number_limit', 'requested')
        warning = bool(machine.failed or machine.dropped)
        self.document['session'].update(
            state=('completed_with_warnings' if warning else 'completed') if normal else 'failed',
            stop_reason=reason, ended_at=datetime.now().astimezone().isoformat(),
            elapsed_s=elapsed,
            counters={'images': machine.saved, 'failed': machine.failed,
                      'dropped': machine.dropped, 'cycle': machine.cycle,
                      'motion_pairs': self.pair_count})
        self._json()

    def close(self):
        for handle in self.handles.values():
            handle.close()
        self.handles.clear()
        if hasattr(self, 'frames'):
            self.frames.close()
        if self.lock is not None:
            self.lock.close()
            self.lock = None
