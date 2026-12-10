"""Cross-platform LE recording core, independent of Linux Session and native helpers.

One owner per clip. Readers consume diagnostics only; the calling thread owns
the lifecycle. Source-specific arguments and output mapping are separate so
M2/M3 can insert exact crop / pre-crop preview splitting at this boundary.
"""
from copy import deepcopy
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone

from capture_common.files import atomic_bytes, json_bytes
from .runtime import pts_rows
from .finalization import compare_manifests
from .le_process import spawn, shutdown
from .le_startup import (Stability, Observations, clock_sample, tee_path, write_provenance,
                         MAX_PREPARATION_BYTES, driver_clock_contract)
from .le_spatial import RecordingSpatial
from .spatial import crop_filter
from .le_preview import Preview, preview_filter, preview_output


@dataclass(frozen=True)
class Mode:
    width: int
    height: int
    pixel_format: str
    fps: Fraction

    def __post_init__(self):
        if type(self.width) is not int or type(self.height) is not int or min(self.width, self.height) <= 0:
            raise ValueError('Source dimensions must be positive integers')
        if isinstance(self.fps, bool):
            raise ValueError('FPS must be a positive number')
        rate = Fraction(str(self.fps))
        if rate <= 0:
            raise ValueError('FPS must be positive')
        object.__setattr__(self, 'fps', rate)
        if self.pixel_format not in ('MJPG', 'H264', 'YUYV', 'UYVY', 'NV12'):
            raise ValueError('Unsupported LE input format')

    def metadata(self):
        return {**asdict(self), 'fps': str(self.fps)}


def validate_exposure(exposure_ms, mode):
    if exposure_ms is None:
        return
    if isinstance(exposure_ms, bool):
        raise ValueError('Exposure must be milliseconds')
    value = Fraction(str(exposure_ms))
    if value <= 0 or value > 1000 / mode.fps:
        raise ValueError('Manual exposure_ms must be positive and <= frame period')


def select_advertised_mode(modes, width, height, pixel_format, fps):
    wanted = Mode(width, height, pixel_format, fps)
    if not any(m['width'] == width and m['height'] == height and m['pixel_format'] == pixel_format
               and wanted.fps in [Fraction(str(v)) for v in m['fps']] for m in modes):
        raise ValueError('Requested mode is not an explicitly advertised capture mode')
    return wanted


def directshow_input(moniker, mode):
    if not isinstance(moniker, str) or not moniker.startswith('@device_') or any(c in moniker for c in '\r\n\x00'):
        raise ValueError('An exact resolved DirectShow alternative moniker is required')
    codec = {'MJPG': ['-vcodec', 'mjpeg'], 'H264': ['-vcodec', 'h264'],
             'YUYV': ['-pixel_format', 'yuyv422'], 'UYVY': ['-pixel_format', 'uyvy422'],
             'NV12': ['-pixel_format', 'nv12']}[mode.pixel_format]
    return ['-f', 'dshow', *codec, '-video_size', f'{mode.width}x{mode.height}',
            '-framerate', str(mode.fps), '-i', f'video={moniker}']


def recording_command(ffmpeg, source_args, output, duration=None, *, spatial=None, preview=None, progress_file=None, acquisition=None):
    if duration is not None:
        try:
            seconds = Decimal(str(duration))
        except InvalidOperation:
            raise ValueError('Duration must be positive finite seconds') from None
        if isinstance(duration, bool) or not seconds.is_finite() or seconds <= 0:
            raise ValueError('Duration must be positive finite seconds')
    recording_crop = crop_filter(spatial)
    if preview and progress_file is None:
        raise ValueError('Binary preview requires a separate progress file')
    argv = [str(ffmpeg), '-hide_banner', '-n', '-nostats', '-loglevel', 'info',
            '-progress', str(progress_file) if preview else 'pipe:1', '-stats_period', '0.2',
            '-copyts', '-start_at_zero']
    if acquisition is not None:
        argv.remove('-start_at_zero')  # preserve input clock, including its origin
        if duration is not None:
            raise ValueError('Acquisition duration belongs to the logical clip gate')
    if preview:
        argv += ['-filter_complex_threads', '1']
    argv += list(source_args)
    if preview:
        # Split is strictly before the exact recording crop. No recorder scale,
        # selection, FPS conversion or nominal timestamp regeneration.
        record = recording_crop or 'null'
        graph = ('[0:v:0]split=2[r][p];[r]'+record+'[record];[p]'+
                 preview_filter(preview['width'], preview['height'], preview['fps'])+'[preview]')
        argv += ['-filter_complex', graph, '-map', '[record]']
    else:
        argv += ['-map', '0:v:0', *(['-vf', recording_crop] if recording_crop else [])]
    argv += ['-an', '-c:v', 'ffv1', '-level', '3', '-coder', '1', '-context', '1',
             '-slicecrc', '1', '-threads', '0', '-fps_mode', 'passthrough', '-enc_time_base', '1:1000000']
    if duration is not None:
        argv += ['-t', format(seconds, 'f')]
    if acquisition is None:
        argv += ['-f', 'matroska', str(output)]
    else:
        argv += ['-stats_enc_pre', str(acquisition/'source.timestamps'),
                 '-stats_enc_pre_fmt', '{n} {ptsi} {tbi} {pts} {tb}',
                 '-f', 'tee', '[f=matroska]'+tee_path(output)+
                 '|[f=framecrc:flush_packets=1]'+tee_path(acquisition/'encoded.framecrc')]
    if preview:
        argv += preview_output(format(seconds, 'f') if duration is not None else None)
    return argv


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _version(executable):
    result = subprocess.run([str(executable), '-version'], capture_output=True, timeout=10, check=True)
    return result.stdout.decode('utf-8', 'replace').splitlines()[0]


def _lines(pipe):
    """Drain bytes continuously, limiting individual parser lines to 16 KiB."""
    pending = b''
    while chunk := pipe.read1(4096):
        pending += chunk
        while b'\n' in pending:
            line, pending = pending.split(b'\n', 1)
            yield line[:16384].decode('utf-8', 'replace')
        if len(pending) > 16384:
            yield pending[:16384].decode('utf-8', 'replace')
            pending = b''
    if pending:
        yield pending.decode('utf-8', 'replace')


def probe_stream(video, ffprobe, timeout=120):
    result = subprocess.run([str(ffprobe), '-v', 'error', '-count_packets', '-show_streams',
                             '-show_format', '-of', 'json', str(video)], capture_output=True,
                            timeout=timeout, check=True)
    if result.stderr.strip():
        raise ValueError('Container probe reported structural errors: ' + result.stderr.decode('utf-8', 'replace')[:1000])
    data = json.loads(result.stdout)
    streams = data.get('streams', [])
    if len(streams) != 1 or streams[0].get('codec_name') != 'ffv1' or streams[0].get('codec_type') != 'video':
        raise ValueError('Output must contain exactly one FFV1 video stream')
    if 'matroska' not in data.get('format', {}).get('format_name', ''):
        raise ValueError('Output is not Matroska')
    stream = streams[0]
    if int(stream.get('nb_read_packets', 0)) <= 0 or Fraction(stream.get('time_base', '0')) <= 0:
        raise ValueError('No usable video packets/time base')
    return stream


def packet_manifest(video, destination, ffprobe, timeout):
    """Resolved executable variant of the existing disk-backed manifest path."""
    with destination.open('xb') as rows, destination.with_suffix('.errors').open('xb') as errors:
        result = subprocess.run([str(ffprobe), '-v', 'error', '-select_streams', 'v:0', '-show_packets',
                                 '-show_entries', 'packet=pts_time,size,data_hash,flags', '-show_data_hash', 'sha256',
                                 '-of', 'compact=p=0:nk=0', str(video)],
                                stdout=rows, stderr=errors, timeout=timeout)
    if result.returncode or destination.with_suffix('.errors').stat().st_size:
        raise ValueError('Packet payload manifest probe failed; see private evidence')


def remux(live, candidate, log, ffmpeg, timeout, *, selection=None):
    filters = []
    if selection is not None:
        start, end = selection
        filters = ['-bsf:v', f'noise=drop=lt(n\\,{start})+gte(n\\,{end}),setts=pts=PTS-STARTPTS:dts=DTS-STARTDTS']
    with log.open('xb') as errors:
        subprocess.run([str(ffmpeg), '-hide_banner', '-n', '-nostdin', '-v', 'warning',
                        '-copyts', '-start_at_zero', '-i', str(live), '-map', '0:v:0', '-an',
                        '-c:v', 'copy', '-fps_mode', 'passthrough', *filters, '-f', 'matroska', str(candidate)],
                       stdout=subprocess.DEVNULL, stderr=errors, timeout=timeout, check=True)


def write_pts(video, destination, expected_packets, ffprobe, timeout=120):
    """Disk-backed probe; all handles close before publication/removal on Windows."""
    raw = destination.with_suffix('.packets.tmp')
    errors = destination.with_suffix('.probe-errors.tmp')
    temporary = destination.with_suffix('.pts.tmp')
    try:
        with raw.open('xb') as data, errors.open('xb') as err:
            subprocess.run([str(ffprobe), '-v', 'error', '-select_streams', 'v:0', '-show_packets',
                            '-show_entries', 'packet=pts_time', '-of', 'csv=p=0', str(video)],
                           stdout=data, stderr=err, timeout=timeout, check=True)
        if errors.stat().st_size:
            raise ValueError('Packet probe reported errors')
        count = duplicates = 0
        source_origin = None
        first = last = previous = max_gap = Decimal(0)
        with raw.open(encoding='utf-8') as data, temporary.open('x', encoding='utf-8', newline='\n') as out:
            for line in data:
                if line.strip():
                    source_origin = line.strip()
                    break
            data.seek(0)
            out.write('# timecode format v2\n')
            for last in pts_rows(data):
                if count:
                    gap = last - previous
                    duplicates += gap == 0
                    max_gap = max(max_gap, gap)
                out.write(f'{last:.6f}\n')
                previous = last
                count += 1
            out.flush()
            os.fsync(out.fileno())
        if not count or count != expected_packets:
            raise ValueError('PTS count does not equal verified video packet count')
        os.link(temporary, destination)  # atomic no-overwrite, same filesystem
        return {'count': count, 'first_ms': float(first), 'last_ms': float(last),
                'duplicate_pts': duplicates, 'max_interval_ms': float(max_gap),
                'measured_fps': float(Decimal(count - 1) * 1000 / last) if count > 1 and last > 0 else None,
                'source': 'ffprobe-finalized-ffv1-video-packet-pts', 'units': 'ms',
                'origin': 'first-recorded-video-packet', 'sensor_exposure_start': False,
                'source_first_packet_pts_s': source_origin,
                'exact_missing_frames': None, 'authoritative_sequence_available': False}
    finally:
        for path in (raw, errors, temporary):
            path.unlink(missing_ok=True)


def decode_diagnostics(video, log, ffmpeg, timeout=120):
    with log.open('xb') as err:
        # The null sink verifies decoded frames and does not use container tags.
        result = subprocess.run([str(ffmpeg), '-hide_banner', '-v', 'warning', '-threads', '1',
                                 '-i', str(video), '-map', '0:v:0', '-map_metadata:s:v:0', '-1',
                                 '-an', '-fps_mode', 'passthrough',
                                 '-enc_time_base', '1:1000000', '-f', 'null', '-'], stdout=subprocess.DEVNULL, stderr=err, timeout=timeout)
    count, examples, corruption = 0, [], False
    with log.open(encoding='utf-8', errors='replace') as lines:
        for line in lines:
            count += 1
            corruption |= any(word in line.lower() for word in ('crc', 'corrupt', 'invalid data', 'error while decoding'))
            if len(examples) < 20:
                examples.append(line.strip()[:1000])
    if result.returncode and not corruption:
        raise ValueError('Read-only decoder could not run successfully; see decode evidence')
    return {'returncode': result.returncode, 'diagnostic_lines': count, 'examples': examples,
            'log': str(log), 'corruption_diagnostic_detected': corruption,
            'corrupt_frame_count': None, 'frame_localization_complete': False}


class Recorder:
    """Explicit start/poll/stop/close API; no scheduling or background lifecycle."""
    def __init__(self, camera, mode, output, *, ffmpeg='ffmpeg', ffprobe='ffprobe',
                 controls=None, source_args=None, startup_timeout=None, stall_timeout=15,
                 graceful_timeout=15, inspection_timeout=120, roi_file=None, recording_mode='fov', config_cwd=None,
                 preview=False, preview_width=640, preview_fps=10, headless=False, backend=None, control_adapter=None):
        self.camera, self.mode, self.output = dict(camera), mode, Path(output)
        self.ffmpeg, self.ffprobe = ffmpeg, ffprobe
        self.backend = backend or ('v4l2' if camera.get('backend') == 'v4l2' else 'dshow')
        if self.backend not in ('v4l2', 'dshow'):
            raise ValueError('Unsupported LE backend')
        self.control_adapter = control_adapter
        self.controls = controls or {name: {'requested': None, 'actual': None, 'verification': 'unknown'}
                                     for name in ('exposure', 'gain', 'white_balance')}
        if control_adapter is not None:
            self.controls = control_adapter.metadata
        self.source_args = source_args  # camera-free synthetic injection, not exposed by CLI
        self.startup_timeout = (max(15, float(max(Fraction(2), 15/mode.fps) + 12/mode.fps + 3))
                                if startup_timeout is None else startup_timeout)
        self.stall_timeout = stall_timeout
        self.graceful_timeout, self.inspection_timeout = graceful_timeout, inspection_timeout
        self.state, self.result = 'IDLE', None
        self.spatial = RecordingSpatial(mode.width, mode.height, roi_file=roi_file, cwd=config_cwd, recording_mode=recording_mode)
        self.process = self.job = None
        self.lock = threading.Lock()
        self.readers = []
        self.preview = Preview(mode, enabled=preview, width=preview_width, fps=preview_fps, headless=headless)
        self.preview_config = None
        self.progress_file = None
        self.progress_offset = 0
        self.progress_pending = ''

    def _source(self):
        if self.source_args is not None:
            return self.source_args
        if self.backend == 'v4l2':
            from .le_linux import v4l2_input
            return v4l2_input(self.camera.get('device'), self.mode)
        return directshow_input(self.camera.get('alternative_name'), self.mode)

    def _prepare_source(self):
        if self.backend == 'v4l2' and self.source_args is None:
            from .le_linux import verify_device
            verify_device(self.camera)
        if self.control_adapter:
            self.control_adapter.apply()

    def open_preview(self):
        if self.state in ('IDLE', 'COMPLETED_WITH_INTEGRITY_WARNINGS'):
            if self.preview.enabled and not self.preview.closing and not self.preview.idle_process:
                self._prepare_source()
            self.preview.start_idle(self.ffmpeg, self._source(), self.spatial.summary())

    def set_preview(self, action, value=None):
        if self.state in ('FAILED', 'CLOSED', 'FINALIZING'):
            raise RuntimeError('Preview mutation unavailable in this recorder state')
        active = self.state in ('STARTING', 'RECORDING')
        message = None
        if action in ('on', 'off'):
            message = self.preview.set_enabled(action == 'on', active=active, branch_available=self.preview_config is not None)
            if not active:
                if action == 'off':self.preview.stop_idle()
                else:self.open_preview()
        elif action == 'width':self.preview.set_width(value)
        elif action == 'fps':self.preview.set_fps(value)
        else:raise ValueError('Use preview on/off/status/width PIXELS/fps VALUE')
        return dict(self.preview.status(), message=message)

    def _update_frame_progress(self, line):
        if line.startswith('frame='):
            frame = int(line.split('=', 1)[1])
            with self.lock:
                if frame > self.frames:
                    if not self.frames:self.first_frame_progress_at = time.monotonic()
                    self.frames, self.last_frame_at = frame, time.monotonic()

    def _read_progress_file(self):
        if self.progress_file is None or not self.progress_file.exists():return
        with self.progress_file.open('rb') as stream:
            stream.seek(self.progress_offset)
            chunk = stream.read(65536)
            self.progress_offset += len(chunk)
        self.progress_pending += chunk.decode('ascii')
        lines = self.progress_pending.split('\n')
        self.progress_pending = lines.pop()
        if len(self.progress_pending)>16384:raise ValueError('Invalid oversized progress line')
        for line in lines:self._update_frame_progress(line)

    def _require_idle(self):
        # A completed clip is an idle UI period; FAILED/CLOSED never admit changes.
        if self.state not in ('IDLE', 'COMPLETED_WITH_INTEGRITY_WARNINGS'):
            raise RuntimeError('Recording spatial selection/reload is idle-only; stop the clip first')

    def set_recording_mode(self, mode):
        self._require_idle()
        self.spatial.set_mode(mode)
        return self.spatial.summary()

    def load_roi(self, path):
        self._require_idle()
        candidate = RecordingSpatial(self.mode.width, self.mode.height, roi_file=path,
                                     recording_mode=self.spatial.spatial.recording_mode)
        if candidate.selection.data is None:
            raise ValueError('ROI unavailable: ' + (candidate.selection.reason or candidate.selection.status))
        self.spatial = candidate  # validation finishes before replacing the valid snapshot
        self.preview.update_roi(candidate.summary())
        return self.spatial.summary()

    def start(self, stem, duration=None):
        if self.state not in ('IDLE', 'COMPLETED_WITH_INTEGRITY_WARNINGS'):
            raise RuntimeError('Recorder is not ready for start')
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,120}', stem) or stem in ('.', '..'):
            raise ValueError('Invalid output stem')
        source = self._source()
        # Validate duration before reserving any output identity.
        clip_spatial = self.spatial.summary()
        preview_config = self.preview.config() if self.preview.enabled else None
        recording_command(self.ffmpeg, source, 'validation-only.mkv', duration, spatial=clip_spatial,
                          preview=preview_config, progress_file='validation-only.progress')
        self.output.mkdir(parents=True, exist_ok=True)
        self.stem = stem
        self.paths = {suffix: self.output / (stem + '.' + suffix) for suffix in ('mkv', 'pts', 'json', 'log', 'timestamps.jsonl')}
        if any(path.exists() for path in self.paths.values()):
            raise FileExistsError('Output identity already exists')
        self.private = self.output / ('.' + stem + '.pending')
        self.private.mkdir()  # reservation remains as failure evidence / prevents races
        self.live = self.private / 'recording.mkv'
        self.duration = duration
        self.preview.stop_idle()  # owner exit/reap/release must precede recording spawn
        self.preview_config = preview_config
        if preview_config is None:
            self.preview.slot = None
            self.preview.last_receiver = None
            self.preview.error = None
            self.preview.diagnostics = {'messages': 0, 'examples': []}
        self.progress_file = self.private/'progress.txt' if preview_config else None
        self.progress_offset = 0
        self.progress_pending = ''
        argv = recording_command(self.ffmpeg, source, self.live, spatial=clip_spatial,
                                 preview=preview_config, progress_file=self.progress_file, acquisition=self.private)
        self.begun = self.last_frame_at = time.monotonic()
        self.request_clock = clock_sample()
        self.stability = Stability(self.mode.fps)
        self.observations = Observations(self.private/'encoded.framecrc')
        self.observation_log = (self.private/'observations.jsonl').open('x')
        self.gate_start = self.gate_end = self.gate_pts = None
        self.ready = None
        self.phase = 'opening'
        self.controls_verified = False
        self.startup_diagnostic_count = 0
        self.last_packet_at = self.begun
        self.frames, self.observed, self.reader_error = 0, None, None
        self.first_frame_progress_at = None
        self.source_diagnostics = {'drop_messages': 0, 'error_messages': 0, 'examples': []}
        self.state = 'STARTING'
        self.result = None
        self.metadata = {'application': 'vrecorder_le.py', 'name': stem, 'backend': 'linux-le-v4l2' if self.backend == 'v4l2' else 'windows-le', 'status': 'preparing', 'camera': self.camera,
                         'requested_mode': self.mode.metadata(), 'controls': self.controls,
                         'recording_start_requested_utc': datetime.now(timezone.utc).isoformat(),
                         'command': argv, 'duration_s': duration, 'spatial': clip_spatial,
                         'preview_start': self.preview.status(),
                         'startup': {'requested_clock': self.request_clock, 'criteria': self.stability.criteria,
                                     'timeout_s': self.startup_timeout, 'preparation_byte_limit': MAX_PREPARATION_BYTES,
                                     'policy': 'queue one start; accept next key packet after measured readiness'}}
        try:
            self.metadata['versions'] = {'ffmpeg': _version(self.ffmpeg), 'ffprobe': _version(self.ffprobe)}
            self.metadata['executable_builds'] = {name: {'path': shutil.which(str(executable)),
                                                         'sha256': sha256(shutil.which(str(executable)))}
                                                  for name, executable in (('ffmpeg', self.ffmpeg), ('ffprobe', self.ffprobe))}
            self.log = self.paths['log'].open('xb')
            self._prepare_source()
            self.metadata['source_clock_contract'] = driver_clock_contract(self.camera, self.backend, self.source_args is not None)
            self.process, self.job = spawn(argv)
            self.readers = [threading.Thread(target=self._diagnostics, daemon=True)]
            if preview_config:
                self.preview.attach(self.process.stdout, preview_config, clip_spatial)
            else:
                self.readers.append(threading.Thread(target=self._progress, daemon=True))
            for reader in self.readers:
                reader.start()
            self.metadata['preview_start'] = self.preview.status()
        except BaseException as exc:
            self._failure(exc)
            raise
        return self.status()

    def _progress(self):
        try:
            for line in _lines(self.process.stdout):
                self._update_frame_progress(line)
        except Exception as exc:
            self.reader_error = str(exc)

    def _diagnostics(self):
        input_block = False
        try:
            for line in _lines(self.process.stderr):
                self.log.write((line + '\n').encode('utf-8'))
                lower = line.lower()
                # A tee configuration option is not a source-drop observation.
                dropped = 'drop' in lower.replace('drop_pkts_on_overflow', '') or 'buffer too full' in lower
                errored = any(word in lower for word in ('error', 'corrupt', 'invalid'))
                preview_message = self.preview_config is not None and self.preview.observe_diagnostic(line)
                if (dropped or errored) and not preview_message:
                    self.source_diagnostics['drop_messages'] += dropped
                    self.source_diagnostics['error_messages'] += errored
                    if len(self.source_diagnostics['examples']) < 20:
                        self.source_diagnostics['examples'].append(line[:2000])
                if line.startswith('Input #0,'):
                    input_block = True
                elif line.startswith(('Input #', 'Output #', 'Stream mapping:')):
                    input_block = False
                if input_block and 'Video:' in line:
                    if self.backend == 'v4l2':
                        from .le_linux import parse_input
                        observed = parse_input(line)
                        if observed:
                            with self.lock:
                                self.observed = observed
                        continue
                    match = re.search(
                        r'Video:\s*(\w+).*?\s(\d+)x(\d+)(?:\s*(?:,|\[|$))'
                        r'.*?\b(\d+(?:\.\d+)?)\s+fps\b',
                        line
                    )
                    if match:
                        with self.lock:
                            self.observed = {'codec': match[1], 'width': int(match[2]), 'height': int(match[3]),
                                             'fps': match[4], 'evidence': line[:2000],
                                             'verification_scope': 'FFmpeg negotiated input stream diagnostic; not sensor cadence'}
        except Exception as exc:
            self.reader_error = str(exc)

    def _verify_input(self):
        if not self.observed:
            raise ValueError('FFmpeg did not supply verifiable negotiated input mode')
        actual = self.observed
        expected_codec = {'MJPG': 'mjpeg', 'H264': 'h264'}.get(self.mode.pixel_format, 'rawvideo')
        if self.source_args is not None and actual['codec'] == 'wrapped_avframe':
            expected_codec = 'wrapped_avframe'  # FFmpeg 8 lavfi test source; never DirectShow
        if (actual['width'], actual['height']) != (self.mode.width, self.mode.height) or actual['codec'] != expected_codec:
            raise ValueError('FFmpeg negotiated a different source geometry/codec')
        # FFmpeg formats fps to two decimal places in diagnostics. This tolerance
        # describes that textual evidence only; packet-derived measured FPS is separate.
        if abs(Fraction(actual['fps']) - self.mode.fps) > Fraction(5, 1000):
            raise ValueError('FFmpeg negotiated a different source FPS')
        raw_format = {'YUYV': 'yuyv422', 'UYVY': 'uyvy422', 'NV12': 'nv12'}.get(self.mode.pixel_format)
        if raw_format and raw_format not in actual['evidence']:
            raise ValueError('FFmpeg negotiated a different source pixel format')

    def _observe_packets(self, *, final=False):
        anchor = clock_sample()
        now = anchor['monotonic_ns'] / 1e9
        rows = self.observations.read()
        for row in rows:
            row['clock'] = anchor
            if not hasattr(self, 'source_observer') or self.source_observer.closed:
                self.source_observer = (self.private/'source.timestamps').open()
            values = self.source_observer.readline().split()
            if len(values) != 5 or int(values[0]) != row['index']:
                raise ValueError('Unavailable input timestamp at encoded packet observation')
            row['source_pts'], row['source_time_base'] = int(values[1]), values[2]
            pts = row['source_pts'] * Fraction(row['source_time_base'])
            self.observation_log.write(json.dumps(row, separators=(',', ':'))+'\n')
            self.last_packet_at = now
            if row['index'] == 0:
                self.metadata['startup']['stabilization_started_clock'] = anchor
                self.metadata['startup']['preparation_count_scope'] = 'encoded packets; sensor frame count unavailable'
            if final:
                continue
            if self.state == 'STARTING':
                self.phase = 'stabilizing'
                evidence = self.stability.add(pts, now)
                if evidence and self.controls_verified:
                    if self.ready is None:
                        self.ready = dict(evidence, accepted_clock=anchor,
                                          acquisition_packet_index=row['index'])
                        self.metadata['startup']['readiness'] = self.ready
                    elif row['key']:
                        self.gate_start, self.gate_pts = row['index'], pts
                        self.state, self.phase = 'RECORDING', 'recording'
                        self.metadata['status'] = 'recording'
                        self.metadata['startup'].update(first_packet_index=row['index'],
                                                       excluded_preparation_packets=row['index'],
                                                       first_encoded_source_pts_s=str(pts), gate_clock=anchor)
                        self.metadata['recording_started_monotonic'] = now
                    if self.state == 'STARTING':
                        self.phase = 'ready-awaiting-keyframe'
                else:
                    self.ready = None
            if self.state == 'RECORDING' and self.gate_end is None and self.duration is not None:
                if pts - self.gate_pts >= Fraction(str(self.duration)):
                    self.gate_end = row['index']
        self.observation_log.flush()

    def poll(self):
        self.preview.check()
        if self.state not in ('STARTING', 'RECORDING'):
            return self.status()
        try:
            self._read_progress_file()
            if self.reader_error:
                raise RuntimeError('Diagnostic reader failed: ' + self.reader_error)
            now = time.monotonic()
            if self.observed and not self.controls_verified:
                self._verify_input()
                if self.control_adapter and self.process.poll() is None:
                    self.control_adapter.verify()
                self.controls_verified = True
            diagnostic_count = self.source_diagnostics['drop_messages'] + self.source_diagnostics['error_messages']
            if self.state == 'STARTING' and diagnostic_count != self.startup_diagnostic_count:
                self.stability.window.clear()
                self.stability.resets += 1
                self.ready = None
            self.startup_diagnostic_count = diagnostic_count
            self._observe_packets()
            if self.gate_end is not None:
                return self.stop(reason='duration')
            if self.process.poll() is not None:
                raise RuntimeError('Source ended unexpectedly before clip duration/user stop')
            if self.state == 'STARTING':
                if self.live.exists() and self.live.stat().st_size > MAX_PREPARATION_BYTES:
                    raise OverflowError('LE preparation disk budget exceeded')
                if now - self.begun > self.startup_timeout:
                    raise TimeoutError('LE startup preparation timeout: ' + self.stability.last_reason + '; phase=' + self.phase)
            if now - self.last_packet_at > self.stall_timeout:
                raise TimeoutError('Encoded packet delivery stopped progressing')
            if self.state == 'RECORDING' and self.duration is not None:
                if now - self.metadata['recording_started_monotonic'] > float(self.duration) + self.stall_timeout:
                    raise TimeoutError('Source timestamps did not reach requested clip duration')
        except Exception as exc:
            self._failure(exc)
            raise
        return self.status()

    def stop(self, *, reason='user-stop'):
        if self.state not in ('STARTING', 'RECORDING'):
            raise RuntimeError('No active recording to stop')
        if self.gate_start is None:
            return self._cancel(reason)
        self.state = 'FINALIZING'
        self.phase = 'finalizing'
        try:
            if self.control_adapter and self.process.poll() is None:
                self.control_adapter.verify()
            if self.preview.receiver:self.preview.receiver.stop.set()
            forced = shutdown(self.process, graceful=self.graceful_timeout)
            self.metadata.update(forced_termination=forced, ffmpeg_returncode=self.process.returncode)
            self._read_progress_file()
            self._release()
            self._observe_packets(final=True)
            self.observation_log.close()
            if hasattr(self, 'source_observer'):
                self.source_observer.close()
            if self.observations.pending:
                raise ValueError('Truncated packet observation at source shutdown')
            if self.gate_end is None:
                self.gate_end = self.observations.count
            if forced or self.process.returncode != 0:
                raise RuntimeError('FFmpeg did not finish gracefully: forced=%s rc=%s' % (forced, self.process.returncode))
            if self.reader_error or not self.frames:
                raise RuntimeError(self.reader_error or 'No recorded frames')
            self._verify_input()
            candidate = self.private / 'candidate.mkv'
            remux(self.live, candidate, self.private/'remux.log', self.ffmpeg, self.inspection_timeout,
                  selection=(self.gate_start, self.gate_end))
            stream = probe_stream(candidate, self.ffprobe, self.inspection_timeout)
            if (stream['width'], stream['height']) != (self.metadata['spatial']['recorded_width'], self.metadata['spatial']['recorded_height']):
                raise ValueError('Final video geometry differs from requested recording view')
            packet_count = int(stream['nb_read_packets'])
            live_manifest, candidate_manifest = self.private/'live.packets', self.private/'candidate.packets'
            packet_manifest(self.live, live_manifest, self.ffprobe, self.inspection_timeout)
            packet_manifest(candidate, candidate_manifest, self.ffprobe, self.inspection_timeout)
            selected_manifest = self.private/'selected.packets'
            with live_manifest.open() as source, selected_manifest.open('x') as selected:
                for index, line in enumerate(source):
                    if self.gate_start <= index < self.gate_end:
                        selected.write(line)
            self.metadata['startup'].update(selected_packet_range=[self.gate_start, self.gate_end],
                                            acquisition_packets=self.observations.count,
                                            excluded_shutdown_tail_packets=self.observations.count-self.gate_end)
            if packet_count != self.gate_end - self.gate_start:
                raise ValueError('Gated packet count differs from finalized clip')
            comparison = compare_manifests(selected_manifest, candidate_manifest, packet_count,
                                           collect_changes=True, fps=self.mode.fps)
            contract = driver_clock_contract(self.camera, self.backend, self.source_args is not None)
            if contract != self.metadata['source_clock_contract']:
                raise ValueError('Source clock configuration changed during acquisition')
            private_provenance = self.private/'timestamps.jsonl'
            alignment = write_provenance(self.private/'source.timestamps', self.private/'observations.jsonl',
                                         candidate_manifest, private_provenance, self.gate_start, self.gate_end,
                                         self.backend, self.source_args is not None, driver_clock=contract)
            alignment['file'] = str(self.paths['timestamps.jsonl'])
            alignment['sha256'] = sha256(private_provenance)
            self.metadata['alignment'] = alignment
            private_pts = self.private / (self.stem + '.pts')
            timing = write_pts(candidate, private_pts, packet_count, self.ffprobe, self.inspection_timeout)
            diagnostics = decode_diagnostics(candidate, self.private / 'decode.log', self.ffmpeg, self.inspection_timeout)
            digest = sha256(candidate)
            live_digest = sha256(self.live)
            warnings = ['Reduced integrity coverage: native FFV1 frame/slice CRC localization unavailable']
            if alignment['source_duplicate_intervals'] or alignment['microsecond_mux_adjustments']:
                warnings.append('Source timestamp duplicates/mux adjustments retained in frame provenance; inspect alignment metadata')
            if not alignment['utc_mapping_available']:
                warnings.append('Source-to-UTC mapping unavailable or invalid; original source clock and host observations retained')
            if self.control_adapter:
                warnings.extend(self.controls.get('warnings', []))
                if self.controls.get('verification') != 'stream-readback':
                    warnings.append('Camera controls not verified during streaming; inspect controls metadata')
            else:
                warnings.append('Camera controls were not applied/verified by M1; actual state is unknown')
            if self.source_diagnostics['drop_messages'] or self.source_diagnostics['error_messages']:
                warnings.append('Capture diagnostics reported possible data loss/errors; exact sensor drop count unknown')
            if comparison['changed_packet_count']:
                warnings.append('Remux payload SHA differences detected; affected packet evidence retained')
            if diagnostics['diagnostic_lines']:
                warnings.append('Read-only decoder reported diagnostics; see retained decode log')
            self.metadata.update(status='completed_with_integrity_warnings', stop_reason=reason,
                                 controls=deepcopy(self.controls),
                                 session_status='completed_with_integrity_warnings',
                                 recording_stop_utc=datetime.now(timezone.utc).isoformat(),
                                 recording_stop_monotonic=time.monotonic(), ffmpeg_returncode=self.process.returncode,
                                 reported_frames=self.frames, first_acquisition_frame_progress_monotonic=self.first_frame_progress_at,
                                 forced_termination=False, verified_source_mode=self.observed,
                                 output_stream=stream, packet_count=packet_count, timing=timing,
                                 pts={**timing, 'frames': timing['count'], 'time_base': stream['time_base']},
                                 capture_context={'requested_mode': [self.mode.width, self.mode.height, self.mode.pixel_format, float(self.mode.fps)]},
                                 preview=dict(self.preview.status(), recording_branch_available=self.preview_config is not None),
                                 source_diagnostics=self.source_diagnostics,
                                 integrity={'status': 'completed_with_integrity_warnings', 'structural_ok': True, 'publication_performed': True,
                                            'verification_coverage': {'packet_pts': True, 'sha256': True,
                                                                      'read_only_decode': True, 'native_crc': False,
                                                                      'original_source_timestamps': True,
                                                                      'live_candidate_payload_comparison': True},
                                            'corrupt_frame_count': None, 'corrupt_fraction': None,
                                            'decode': diagnostics, 'payload_comparison': comparison, 'warnings': warnings},
                                 artifacts={k: str(p) for k, p in self.paths.items()},
                                 private_evidence=str(self.private), live_video_sha256=live_digest,
                                 finalized_candidate_sha256=digest,
                                 final_video_sha256=digest, pts_sha256=sha256(private_pts))
            with self.paths['log'].open('ab') as log:
                log.write(('Video finalized; publishing with integrity warnings.\n' + '\n'.join(warnings) + '\n').encode('utf-8'))
                log.flush()
                os.fsync(log.fileno())
            # No overwrite; metadata is the completion marker and commits last.
            for durable in (candidate, private_provenance):
                with durable.open('r+b') as finalized:
                    os.fsync(finalized.fileno())
            published = []
            try:
                os.link(candidate, self.paths['mkv'])
                published.append(self.paths['mkv'])
                os.link(private_pts, self.paths['pts'])
                published.append(self.paths['pts'])
                os.link(private_provenance, self.paths['timestamps.jsonl'])
                published.append(self.paths['timestamps.jsonl'])
                atomic_bytes(self.paths['json'], json_bytes(self.metadata), replace=False)
            except Exception:
                # Roll back only links created by this transaction, never a
                # conflicting preexisting artifact. Private evidence remains.
                for path in reversed(published):
                    path.unlink(missing_ok=True)
                raise
            cleanup = (candidate, private_pts) if comparison['changed_packet_count'] else (self.live, candidate, private_pts)
            for path in cleanup:
                try:
                    path.unlink()
                except OSError:
                    pass  # completed transaction stands; retained link is evidence
            self.state = 'COMPLETED_WITH_INTEGRITY_WARNINGS'
            self.phase = 'completed'
            self.result = dict(self.metadata)
            self.preview_config = None
        except Exception as exc:
            self._failure(exc)
            raise
        # Publication is complete: a display restore failure cannot undo it.
        # Any unreleased idle owner remains tracked and blocks the next start.
        try:
            self.open_preview()
        except Exception as exc:
            self.preview.error = 'Idle preview restore failed: ' + str(exc)
        return self.status()

    def _cancel(self, reason):
        self.phase = 'cancelled-before-gate'
        self.preview.closing = True
        if self.preview.receiver:
            self.preview.receiver.stop.set()
        try:
            forced = shutdown(self.process, graceful=self.graceful_timeout)
            self._release()
            self._observe_packets(final=True)
            self.observation_log.close()
            if hasattr(self, 'source_observer'):
                self.source_observer.close()
            if forced or self.process.returncode != 0:
                raise RuntimeError('Preparation cancellation did not release FFmpeg gracefully')
            self.preview.close()
            self.metadata.update(status='cancelled_before_recording', stop_reason=reason,
                                 publication_performed=False, preparation_packets=self.observations.count)
            atomic_bytes(self.private/'cancelled.json', json_bytes(self.metadata), replace=False)
            self.state = 'IDLE'
            self.result = dict(self.metadata)
            self.preview.closing = False
            return self.status()
        except Exception as exc:
            self._failure(exc)
            raise

    def _release(self):
        if self.process and self.process.poll() is not None and self.preview.channel == 'recording':
            self.preview.detach()
        for reader in self.readers:
            reader.join(timeout=3)
        if any(reader.is_alive() for reader in self.readers):
            self.reader_error = 'FFmpeg diagnostic reader did not finish'
        if self.job:
            self.job.close()
            self.job = None
        if self.process:
            for pipe in (self.process.stdin, self.process.stdout, self.process.stderr):
                if not any(reader.is_alive() for reader in self.readers):
                    pipe.close()
        if hasattr(self, 'log') and not any(reader.is_alive() for reader in self.readers):
            self.log.close()

    def _failure(self, exc):
        self.state = 'FAILED'
        self.preview.closing = True
        if self.preview.receiver:self.preview.receiver.stop.set()
        if self.process and self.process.poll() is None:
            try:
                shutdown(self.process, graceful=self.graceful_timeout)
            except Exception:
                if self.job:
                    self.job.close()
        self._release()
        self.preview.close()
        if hasattr(self, 'observation_log'):
            self.observation_log.close()
            if hasattr(self, 'source_observer'):
                self.source_observer.close()
        if hasattr(self, 'stability'):
            self.metadata.setdefault('startup', {}).update(failure_phase=self.phase,
                                                         last_reason=self.stability.last_reason,
                                                         observed_packets=self.observations.count)
        self.metadata.update(status='failed', session_status='failed', error=str(exc), publication_performed=False,
                             failure_utc=datetime.now(timezone.utc).isoformat())
        if self.process:
            self.metadata['ffmpeg_returncode'] = self.process.returncode
        self.metadata.setdefault('integrity', {}).update(status='failed', publication_performed=False)
        self.result = dict(self.metadata)
        try:
            atomic_bytes(self.private / 'failure.json', json_bytes(self.metadata), replace=False)
        except OSError:
            pass  # retain original exception; disk failure cannot be hidden by reporting

    def status(self):
        return {'state': self.state, 'phase': getattr(self, 'phase', 'idle'),
                'readiness_reason': self.stability.last_reason if hasattr(self, 'stability') else None, 'preview': self.preview.status(), 'spatial': self.spatial.summary(), 'reported_frames': getattr(self, 'frames', 0),
                'verified_source_mode': self.observed if hasattr(self, 'observed') else None,
                'result': self.result}

    def close(self):
        self.preview.closing = True  # finalization must not restore an idle owner
        if self.state in ('STARTING', 'RECORDING'):
            self.stop(reason='session-close')
        self._release()
        self.preview.close()
        if self.state != 'FAILED':
            self.state = 'CLOSED'
