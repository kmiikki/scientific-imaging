"""LE-only measured startup, disk-backed gate observations and clock provenance.

No camera ownership or timestamp repair here. FFV1 packet order is frame order;
publication additionally proves that correspondence against source statistics.
"""
from collections import deque
from fractions import Fraction
import json
import math
from pathlib import Path
import platform
import time


MAX_BACKLOG = 1024 * 1024
MAX_PREPARATION_BYTES = 8 * 1024**3


def clock_sample():
    before = time.monotonic_ns()
    epoch = time.time_ns()
    after = time.monotonic_ns()
    return dict(monotonic_ns=(before + after) // 2, realtime_ns=epoch,
                bracket_ns=after - before)


class Stability:
    """Two-second rolling source AND delivery window; no nominal PTS grid."""
    def __init__(self, fps):
        self.fps = float(fps)
        self.capacity = math.ceil(self.fps * 4) + 64
        if self.capacity > 65536:
            raise ValueError('Mode exceeds bounded LE readiness window capacity')
        self.window_seconds = max(Fraction(2), Fraction(15)/Fraction(fps))
        self.window = deque()
        self.resets = 0
        self.last_reason = 'Awaiting encoded packets'
        self.evidence = None

    @property
    def criteria(self):
        return dict(window_s=float(self.window_seconds), minimum_frames=max(16, math.ceil(self.fps * 1.9)),
                    source_fps_tolerance_fraction=.05, half_window_tolerance_fraction=.10,
                    delivery_fps_tolerance_fraction=.10,
                    maximum_source_gap_s=max(3 / self.fps, .010),
                    maximum_observation_gap_s=max(4 / self.fps, .250),
                    window_capacity=self.capacity,
                    observation_scope='encoded packet delivery, polled host receipt; not sensor exposure')

    def add(self, pts, observed):
        pts = Fraction(pts)
        criteria = self.criteria
        if self.window:
            delta = float(pts - self.window[-1][0])
            if delta <= 0 or delta > criteria['maximum_source_gap_s']:
                self.resets += 1
                self.window.clear()
                self.last_reason = 'Nonpositive timestamp interval or excessive source gap'
        self.window.append((pts, observed))
        # Keep one observation on/before the two-second boundary.
        while len(self.window) > 2 and pts - self.window[1][0] >= self.window_seconds:
            self.window.popleft()
        if len(self.window) > self.capacity:
            raise OverflowError('LE readiness window overflow; no silent observation loss')
        rows = self.window
        if len(rows) < criteria['minimum_frames'] or pts - rows[0][0] < self.window_seconds:
            self.last_reason = 'Insufficient stable timestamp window/sample count'
            return None
        elapsed = float(pts - rows[0][0])
        delivery = observed - rows[0][1]
        source_fps = (len(rows) - 1) / elapsed
        delivery_fps = (len(rows) - 1) / delivery if delivery > 0 else float('inf')
        mid = len(rows) // 2
        half_rates = [(b-a) / float(rows[b][0]-rows[a][0]) for a,b in ((0,mid),(mid,len(rows)-1))]
        observation_gap = max(b[1]-a[1] for a,b in zip(rows, list(rows)[1:]))
        if (abs(source_fps/self.fps-1) > .05 or any(abs(r/self.fps-1) > .10 for r in half_rates)
                or abs(delivery_fps/self.fps-1) > .10 or delivery < .9 * float(self.window_seconds)
                or observation_gap > criteria['maximum_observation_gap_s']):
            self.last_reason = 'Source/delivery FPS, half-window rate or delivery gap outside criteria'
            return None
        self.evidence = dict(frames=len(rows), source_span_s=elapsed, delivery_span_s=delivery,
                             source_fps=source_fps, delivery_fps=delivery_fps, half_window_fps=half_rates,
                             maximum_source_gap_s=max(float(b[0]-a[0]) for a,b in zip(rows,list(rows)[1:])),
                             maximum_observation_gap_s=observation_gap, timestamp_resets=self.resets,
                             criteria=criteria)
        self.last_reason = 'Accepted'
        return self.evidence


class Observations:
    """A flushed framecrc tee supplies key flags and microsecond encoder PTS.

    Files are evidence, not an unbounded in-memory queue. A lag exceeding 1 MiB
    is fatal. Preparation disk use is bounded separately by the controller.
    """
    def __init__(self, path):
        self.path = path
        self.offset = 0
        self.pending = b''
        self.time_base = None
        self.count = 0

    def read(self):
        if not self.path.exists():
            return []
        if self.path.stat().st_size - self.offset > MAX_BACKLOG:
            raise OverflowError('LE packet observation backlog overflow')
        with self.path.open('rb') as stream:
            stream.seek(self.offset)
            chunk = stream.read(MAX_BACKLOG)
        self.offset += len(chunk)
        lines = (self.pending + chunk).split(b'\n')
        self.pending = lines.pop()
        if len(self.pending) > 4096:
            raise ValueError('Oversized packet observation line')
        result = []
        for raw in lines:
            line = raw.decode('ascii')
            if line.startswith('#tb 0: '):
                self.time_base = Fraction(line.split(': ',1)[1])
            elif line.startswith('#'):
                continue
            elif line.strip():
                fields = [v.strip() for v in line.split(',')]
                if self.time_base is None or self.time_base <= 0 or len(fields) < 6 or fields[0] != '0':
                    raise ValueError('Invalid packet observation header/row')
                ticks, size = int(fields[2]), int(fields[4])
                if ticks == -(2**63) or size <= 0:
                    raise ValueError('Missing timestamp or empty encoded packet')
                flags = next((int(v[2:],16) for v in fields[6:] if v.startswith('F=')), 1)
                result.append(dict(index=self.count, pts=ticks, time_base=str(self.time_base),
                                   size=size, key=bool(flags & 1)))
                self.count += 1
        return result


def tee_path(path):
    # First-level tee slave delimiter escaping. Paths follow the closed ] option
    # bracket; do not escape Windows drive colons there. Quote single quotes too.
    return str(path).replace('\\','\\\\').replace("'", "\\'").replace('|','\\|')


def source_time_contract(backend, synthetic):
    return dict(source='FFmpeg decoded input frame PTS (stats_enc_pre ptsi/tbi)',
                clock_domain='synthetic-input' if synthetic else ('V4L2 driver timestamp' if backend=='v4l2' else 'DirectShow sample/graph clock'),
                meaning='Driver/sample timestamp; sensor exposure start is not established',
                sensor_exposure_start=False,
                source_to_host_mapping='unverified; monotonic compatibility is checked observationally for V4L2 only',
                utc_uncertainty_bound_ns=None,
                uncertainty_note='Clock brackets bound host sampling only, not driver/camera latency or clock-domain identity. UTC estimates are not a measured alignment guarantee.')


def driver_clock_contract(camera, backend, synthetic):
    """Recognize only the explicit Linux uvcvideo software-clock contract.

    No V4L2 assumption is exported to DirectShow or hardware timestamp mode.
    Read sysfs, never open a second camera stream or modify driver parameters.
    """
    result = dict(host_monotonic=False, basis='unestablished source clock')
    if backend != 'v4l2' or synthetic:
        return result
    try:
        node = Path(camera['device']).resolve().name
        driver = (Path('/sys/class/video4linux')/node/'device/driver').resolve(strict=True).name
        parameters = Path('/sys/module/uvcvideo/parameters')
        clock = (parameters/'clock').read_text().strip()
        hardware = (parameters/'hwtimestamps').read_text().strip()
        result.update(driver=driver, clock=clock, hwtimestamps=hardware,
                      kernel=platform.release(), boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())
        if driver == 'uvcvideo' and clock == 'CLOCK_MONOTONIC' and hardware in ('0','N'):
            result.update(host_monotonic=True,
                          basis='uvcvideo software timestamp with explicit CLOCK_MONOTONIC parameter; input PTS preserved by copyts',
                          meaning='Host timestamp assigned by UVC driver to buffer at frame boundary; not sensor exposure start')
    except (OSError, KeyError):
        pass  # Unknown domain stays unknown; numeric proximity cannot establish it.
    return result


def write_provenance(pre_stats, observations, selected_manifest, destination, start, end, backend, synthetic, *, driver_clock=None):
    """Join every source frame and selected encoded packet; never zip-truncate.

    stats_enc_pre: n, ptsi, tbi, encoder_pts, encoder_tb. The split/crop cannot
    change source time. Require the input metadata even on older FFmpeg builds;
    missing filter-graph attribution is an explicit failure, not fabricated time.
    """
    count = 0
    first = first_anchor = previous_source = origin_container = None
    duplicates = backwards = mux_adjustments = 0
    compatible = backend == 'v4l2' and not synthetic
    max_offset_change = 0
    clock_jump = False
    previous_anchor = None
    max_bracket = 0
    max_mapping_age_ns = 0
    previous_container = None
    with pre_stats.open() as source, observations.open() as observed, selected_manifest.open() as manifest, destination.open('x') as out:
        for index, observation_line in enumerate(observed):
            values = source.readline().split()
            if len(values) != 5 or int(values[0]) != index:
                raise ValueError('Missing/nonsequential input timestamp provenance')
            n, ticks, tb, encoded, encoded_tb = values
            pts = Fraction(int(ticks)) * Fraction(tb)
            if int(ticks)==-(2**63) or Fraction(tb)<=0:
                raise ValueError('Unavailable original source timestamp')
            record = json.loads(observation_line)
            encoded_time = int(encoded) * Fraction(encoded_tb)
            mux_delta = record['pts'] * Fraction(record['time_base']) - encoded_time
            if record['index'] != index:
                raise ValueError('Source frame / encoded packet index correspondence failed')
            anchor = record['clock']
            offset = anchor['realtime_ns'] - anchor['monotonic_ns']
            if previous_anchor is not None:
                change = abs(offset - previous_anchor)
                max_offset_change = max(max_offset_change, change)
                clock_jump |= change > 1_000_000 + anchor['bracket_ns']
            previous_anchor = offset
            max_bracket = max(max_bracket, anchor['bracket_ns'])
            if not start <= index < end:
                continue
            # Preparation anomalies reset readiness; they are outside the clip.
            # Strict time correspondence applies to every published frame.
            if abs(mux_delta) > Fraction(1,1000000):
                raise ValueError('Source frame / encoded packet correspondence failed')
            if abs(pts-encoded_time) > Fraction(1,1000000):
                raise ValueError('Encoder changed source PTS beyond microsecond quantization')
            mux_adjustments += mux_delta != 0
            packet = dict(v.split('=',1) for v in manifest.readline().strip().split('|'))
            container = Fraction(packet['pts_time'])
            if int(packet['size']) != record['size']:
                raise ValueError('Selected packet size/provenance mismatch')
            if first is None:
                if 'K' not in packet.get('flags', ''):
                    raise ValueError('Selected first container packet is not a keyframe')
                first, origin_container, first_anchor = pts, container, anchor
            if previous_source is not None:
                duplicates += pts == previous_source
                backwards += pts < previous_source
            if previous_source == pts and previous_container != container:
                raise ValueError('Muxing changed a duplicate source timestamp in the published time base')
            if abs((container-origin_container)-(pts-first)) > Fraction(1,1000):
                raise ValueError('Container/source PTS correspondence exceeds millisecond quantization')
            previous_source, previous_container = pts, container
            # This is a compatibility observation, not proof of V4L2 timestamp flags.
            delay = Fraction(anchor['monotonic_ns'],10**9) - pts
            compatible &= 0 <= delay <= 2
            max_mapping_age_ns = max(max_mapping_age_ns, int(abs(delay)*10**9))
            row = dict(frame_index=count, acquisition_packet_index=index, source_pts=int(ticks),
                       source_time_base=tb, source_time_s=str(pts),
                       container_pts_s=str(container), relative_container_pts_s=str(container-origin_container),
                       clock=anchor, observation_kind='host read of flushed encoded-packet statistics',
                       encoded_pts=int(encoded), encoded_time_base=encoded_tb,
                       observed_mux_pts=record['pts'], mux_adjustment_s=str(mux_delta))
            out.write(json.dumps(row,separators=(',',':'))+'\n')
            count += 1
        if source.readline().strip() or manifest.readline().strip() or count != end-start:
            raise ValueError('Source/selected packet provenance counts disagree')
    contract = source_time_contract(backend, synthetic)
    if driver_clock and driver_clock.get('host_monotonic'):
        contract.update(clock_domain='host CLOCK_MONOTONIC (uvcvideo software timestamp)',
                        source_to_host_mapping='identity under recorded driver configuration; per-frame numeric compatibility checked',
                        meaning=driver_clock['meaning'])
    utc_available = bool(driver_clock and driver_clock.get('host_monotonic') and compatible and not clock_jump)
    return dict(**contract, frames=count,
                first_source_time_s=str(first), last_source_time_s=str(previous_source),
                first_container_time_s=str(origin_container),
                relative_pts_mapping='Join frame_index to source_pts * source_time_base; container millisecond rounding is not invertible by offset alone',
                monotonic_compatible_observed=bool(compatible),
                utc_estimate_formula='source_time_s + (clock.realtime_ns-clock.monotonic_ns)/1e9 ONLY if source clock is independently established as host monotonic',
                host_clock_mapping='per-observation bracketed anchors; do not interpolate across a flagged clock jump',
                host_clock_jump_detected=clock_jump, maximum_adjacent_clock_offset_change_ns=max_offset_change,
                source_duplicate_intervals=duplicates, source_backward_intervals=backwards,
                microsecond_mux_adjustments=mux_adjustments,
                driver_clock=driver_clock or {},
                utc_mapping_available=utc_available,
                first_source_utc_estimate_ns=(round(first*10**9) + first_anchor['realtime_ns'] - first_anchor['monotonic_ns']) if utc_available else None,
                maximum_host_clock_bracket_ns=max_bracket,
                estimated_host_clock_offset_uncertainty_ns=max_bracket/2 + max_offset_change,
                estimate_scope='Observed host sampling bracket plus maximum adjacent offset variation; excludes unobserved clock excursions and host UTC synchronization error. Not a guaranteed bound.',
                maximum_source_to_anchor_age_ns=max_mapping_age_ns if compatible else None)
