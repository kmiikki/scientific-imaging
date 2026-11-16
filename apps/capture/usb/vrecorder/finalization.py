"""Bounded structural validation and observational integrity inspection for a candidate.

No camera, GUI or audit harness dependencies. CRC scanner is supplied explicitly;
it must support the recorder's FFV1 v3/ec=1 profile. Nothing is published here.
"""
from decimal import Decimal
import json
import subprocess
import tempfile


def packet_manifest(path, manifest, timeout):
    """Hash encoded payloads, never decoded pixels; stream rows through disk."""
    with manifest.open('xb') as rows, tempfile.TemporaryFile() as errors:
        result = subprocess.run([
            'ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_packets',
            '-show_entries', 'packet=pts_time,size,data_hash',
            '-show_data_hash', 'sha256', '-of', 'compact=p=0:nk=0', str(path),
        ], stdout=rows, stderr=errors, timeout=timeout)
        errors.seek(0)
        diagnostic = errors.read(4096)
        if result.returncode or diagnostic:
            raise ValueError('packet probe failed: ' + diagnostic.decode(errors='replace'))


def manifest_rows(path):
    origin = previous = None
    with path.open() as rows:
        for index, line in enumerate(rows):
            fields = dict(part.split('=', 1) for part in line.strip().split('|'))
            pts = Decimal(fields['pts_time'])
            digest = fields['data_hash']
            size = int(fields['size'])
            if not pts.is_finite() or size <= 0 or not digest.startswith('SHA256:') or len(digest) != 71:
                raise ValueError(f'invalid packet manifest row {index}')
            if previous is not None and pts < previous:
                raise ValueError(f'non-monotonic packet PTS at {index}')
            if origin is None:
                origin = pts
            previous = pts
            yield (pts - origin, size, digest)


class IntegrityFailure(ValueError):
    def __init__(self,message,report):
        super().__init__(message);self.report=report


def compare_manifests(live, candidate, expected_packets, *, collect_changes=False, fps=None):
    """Structural invariants always fatal; policy path collects every payload difference."""
    import itertools
    from fractions import Fraction
    from collections import Counter
    count=0;last=Decimal(0);previous=None;changes=[];histogram=Counter();gaps=[]
    nominal=Fraction(1000)/Fraction(str(fps)) if fps is not None else None
    for index,(before,after) in enumerate(itertools.zip_longest(manifest_rows(live),manifest_rows(candidate))):
        if before is None or after is None:raise ValueError(f'remux packet count mismatch at packet {index}')
        if before[0]!=after[0]:raise ValueError(f'remux packet PTS mismatch at packet {index}')
        if before[1:]!=after[1:]:
            if not collect_changes:raise ValueError(f'remux payload SHA256/size mismatch at packet {index}')
            changes.append(dict(frame_index=index,pts_ms=str(after[0]*1000),live_size=before[1],candidate_size=after[1],live_sha256=before[2],candidate_sha256=after[2]))
        if previous is not None:
            interval=(after[0]-previous)*1000;histogram[format(interval.normalize(),'f')]+=1
            if nominal is not None and Fraction(interval)>nominal:
                gaps.append(dict(after_frame_index=index-1,before_frame_index=index,interval_ms=str(interval),description='observed larger-than-nominal interval; possible dropped frame(s), exact count unknown'))
        previous=after[0];count+=1;last=after[0]
    if count==0 or count!=expected_packets:raise ValueError(f'accepted/muxed packet count mismatch: {expected_packets} vs {count}')
    return dict(packets=count,relative_pts_identical=True,payload_sha256_identical=not changes,
                changed_packet_count=len(changes),changed_packet_indices=[r['frame_index'] for r in changes],payload_changes=changes,
                last_relative_pts_s=str(last),pts_policy='nondecreasing; duplicates preserved',
                timing_gaps=dict(nominal_period_ms=str(nominal) if nominal is not None else None,
                    larger_than_nominal_intervals=len(gaps) if nominal is not None else None,
                    max_interval_ms=format(max((Decimal(k) for k in histogram),default=Decimal(0)),'f'),
                    interval_histogram=dict(histogram),possible_drop_gaps=gaps,possible_drop_count=None))


def check_crc(path, checker, log, timeout):
    """CRC-invalid slices are data; header/framing/read/scanner errors remain fatal."""
    with log.open('xb') as errors:
        command=list(checker) if isinstance(checker,(list,tuple)) else [str(checker)]
        result=subprocess.run([*command,'--assume-v3-ec1',str(path)],stdout=subprocess.PIPE,stderr=errors,text=True,timeout=timeout)
    info=json.loads(result.stdout)
    if (result.returncode not in (0,1) or log.stat().st_size or info['header_crc'] or info['broken_chains'] or info['read_error'] or
        (result.returncode==1 and not info['bad_count']) or (result.returncode==0 and info['bad_count'])):
        raise ValueError('structural/scanner FFV1 integrity failure: '+result.stdout)
    return info


def validate_candidate(live, candidate, *, expected_packets, checker, remaining, policy=None, fps=None, sequence=None, drop_policy=None):
    from .integrity import classify_report,crc_frames
    live_hash=live.with_suffix('.packets.sha256');candidate_hash=candidate.with_suffix('.packets.sha256')
    packet_manifest(live,live_hash,remaining());packet_manifest(candidate,candidate_hash,remaining())
    report=compare_manifests(live_hash,candidate_hash,expected_packets,collect_changes=True,fps=fps)
    report['live_crc']=check_crc(live,checker,live.with_suffix('.crc.log'),remaining())
    report['candidate_crc']=check_crc(candidate,checker,candidate.with_suffix('.crc.log'),remaining())
    if any(report[key]['packets']!=report['packets'] for key in ('live_crc','candidate_crc')):raise ValueError('CRC scanner/manifest packet count mismatch')
    affected=set(report['changed_packet_indices'])|crc_frames(report['live_crc'],report['packets'])|crc_frames(report['candidate_crc'],report['packets'])
    pts={index:row[0]*1000 for index,row in enumerate(manifest_rows(candidate_hash)) if index in affected}
    report=classify_report(report,pts,policy,sequence,drop_policy,fps)
    # CRC/payload anomalies and alert exceedances never veto a usable candidate.
    if report['status']=='failed':raise IntegrityFailure('authoritative missing-frame policy exceeded: '+', '.join(report['policy_failure_reasons']),report)  # USB has no sequence
    import hashlib
    digest=hashlib.sha256()
    with candidate.open('rb') as source:
        for block in iter(lambda:source.read(1024*1024),b''):
            remaining();digest.update(block)
    report.update(structural_ok=True,candidate_sha256=digest.hexdigest())
    return report
