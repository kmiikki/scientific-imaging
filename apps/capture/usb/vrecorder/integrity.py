"""Observational packet/frame alerts; structural publication safety is separate."""
from dataclasses import dataclass,asdict
from fractions import Fraction

CLEAN='clean'
WARNINGS='completed_with_integrity_warnings'
FAILED='failed'
SUCCESS_STATUSES=('completed',CLEAN,WARNINGS)

@dataclass(frozen=True)
class CorruptionPolicy:
    mode: str='tolerant'
    max_corrupt_fraction: float=0.0001
    max_corrupt_frames: int=10
    max_consecutive_corrupt_frames: int=1
    def __post_init__(self):
        if self.mode not in ('strict','tolerant'):raise ValueError('invalid integrity policy')
        fraction=Fraction(str(self.max_corrupt_fraction))
        if not 0<=fraction<=1:raise ValueError('corrupt fraction must be finite and 0..1')
        for value in (self.max_corrupt_frames,self.max_consecutive_corrupt_frames):
            if isinstance(value,bool) or not isinstance(value,int) or value<0:raise ValueError('corrupt limits must be nonnegative integers')

@dataclass(frozen=True)
class DropPolicy:
    """No universal defaults. Future authoritative backend must supply its limits."""
    max_missing_fraction: float|None=None
    max_missing_frames: int|None=None
    max_consecutive_missing_frames: int|None=None
    def __post_init__(self):
        if self.max_missing_fraction is not None and not 0<=Fraction(str(self.max_missing_fraction))<=1:raise ValueError('invalid missing fraction limit')
        for value in (self.max_missing_frames,self.max_consecutive_missing_frames):
            if value is not None and (isinstance(value,bool) or not isinstance(value,int) or value<0):raise ValueError('invalid missing count limit')

def sequence_summary(sequence,frames,fps):
    if sequence is None:
        return dict(sequence_available=False,expected_frames=None,recorded_frames=frames,missing_frames=None,
                    missing_fraction=None,missing_ranges=None,max_consecutive_missing_frames=None)
    if len(sequence)!=frames or not sequence:raise ValueError('authoritative sequence/frame count mismatch')
    if any(isinstance(n,bool) or not isinstance(n,int) or n<0 for n in sequence) or any(b<=a for a,b in zip(sequence,sequence[1:])):raise ValueError('invalid authoritative sequence')
    period=Fraction(1000)/Fraction(str(fps));ranges=[]
    for a,b in zip(sequence,sequence[1:]):
        if b>a+1:ranges.append(dict(first_sequence=a+1,last_sequence=b-1,count=b-a-1))
    expected=sequence[-1]-sequence[0]+1;missing=expected-frames
    return dict(sequence_available=True,expected_frames=expected,recorded_frames=frames,missing_frames=missing,
                missing_fraction=missing/expected,missing_ranges=ranges,max_consecutive_missing_frames=max((r['count'] for r in ranges),default=0),
                boundary_semantics='first through last recorded authoritative sequence; no inferred boundary losses',
                nominal_slots_ms=[str((n-sequence[0])*period) for n in sequence])

def longest_run(indices):
    longest=current=0;previous=None
    for index in sorted(set(indices)):
        current=current+1 if previous is not None and index==previous+1 else 1
        longest=max(longest,current);previous=index
    return longest

def policy_decision(frames,indices,policy=None,missing=None,drop_policy=None):
    if isinstance(frames,bool) or not isinstance(frames,int) or frames<=0:raise ValueError('invalid frame total')
    policy=policy or CorruptionPolicy();drop_policy=drop_policy or DropPolicy();indices=sorted(set(indices))
    if any(isinstance(i,bool) or not isinstance(i,int) or not 0<=i<frames for i in indices):raise ValueError('invalid corrupt frame index')
    count=len(indices);cluster=longest_run(indices);reasons=[]
    if policy.mode=='strict' and count:reasons.append('strict alert: payload/CRC corruption')
    if Fraction(count,frames)>Fraction(str(policy.max_corrupt_fraction)):reasons.append('corrupt fraction exceeded')
    if count>policy.max_corrupt_frames:reasons.append('absolute corrupt frame limit exceeded')
    if cluster>policy.max_consecutive_corrupt_frames:reasons.append('consecutive corrupt frame limit exceeded')
    missing=missing or sequence_summary(None,frames,None)
    confirmed=missing['missing_frames'] if missing['sequence_available'] else None
    missing_reasons_start=len(reasons)
    if confirmed:
        limits=asdict(drop_policy)
        if all(value is None for value in limits.values()):reasons.append('authoritative missing frames require explicit platform/mode drop policy')
        if drop_policy.max_missing_fraction is not None and Fraction(confirmed,missing['expected_frames'])>Fraction(str(drop_policy.max_missing_fraction)):reasons.append('missing fraction exceeded')
        if drop_policy.max_missing_frames is not None and confirmed>drop_policy.max_missing_frames:reasons.append('missing count exceeded')
        if drop_policy.max_consecutive_missing_frames is not None and missing['max_consecutive_missing_frames']>drop_policy.max_consecutive_missing_frames:reasons.append('consecutive missing frame limit exceeded')
    missing_failures=reasons[missing_reasons_start:]
    status=FAILED if missing_failures else WARNINGS if count or confirmed else CLEAN
    return dict(status=status,passed=status!=FAILED,publication_allowed=status!=FAILED,publication_performed=False,
                structural_ok=None,policy_passed=not reasons,threshold_exceeded=bool(reasons),
                threshold_exceedances=reasons,warning_severity='above_policy_threshold' if reasons else 'within_tolerance' if status==WARNINGS else None,
                clean=status==CLEAN,frames_total=frames,frames_recorded=frames,
                corrupt_frames=count,corrupt_fraction=count/frames,corrupt_frame_indices=indices,
                observed_max_consecutive_corrupt_frames=cluster,policy=asdict(policy),drop_policy=asdict(drop_policy),
                policy_failure_reasons=missing_failures,**missing)

def crc_frames(report,frames):
    entries=report.get('bad_frames')
    if entries is None:
        entries=report.get('bad_slices',[])
        if len(entries)!=report['bad_count']:raise ValueError('CRC scanner truncated frame locations')
    indices={r['packet'] for r in entries}
    if any(isinstance(i,bool) or not isinstance(i,int) or not 0<=i<frames for i in indices):raise ValueError('CRC frame index out of bounds')
    if bool(indices)!=bool(report['bad_count']):raise ValueError('CRC locations/count inconsistent')
    if 'bad_frame_count' in report and (len(indices)!=report['bad_frame_count'] or len(entries)!=len(indices) or sum(r['bad_slices'] for r in entries)!=report['bad_count']):raise ValueError('CRC frame report incomplete/inconsistent')
    return indices

def classify_report(report,pts_ms,policy=None,sequence=None,drop_policy=None,fps=None):
    """pts_ms maps affected packet indices to FINAL candidate relative PTS only."""
    frames=report['packets'];live=crc_frames(report['live_crc'],frames);candidate=crc_frames(report['candidate_crc'],frames)
    changed={r['frame_index'] for r in report['payload_changes']};affected=sorted(live|candidate|changed)
    missing=sequence_summary(sequence,frames,fps)
    result=policy_decision(frames,affected,policy,missing,drop_policy)
    anomalies=[]
    for index in affected:
        if index in live and index in candidate:kind='shared_corruption'
        elif index in candidate:kind='candidate_only_corruption'
        elif index in changed:kind='payload_changed_but_crc_valid'
        else:kind='other_integrity_anomaly'
        anomalies.append(dict(frame_index=index,pts_ms=str(pts_ms[index]),type=kind,
                              live_crc_invalid=index in live,candidate_crc_invalid=index in candidate,payload_changed=index in changed))
    result.update(corrupt_pts_ms=[str(pts_ms[i]) for i in affected],anomalies=anomalies,
                  corruption_count_semantics='unique unreliable packet/frame union of live CRC, candidate CRC and changed payload; not slice count',
                  component_root_cause='unknown; classification is observed provenance only')
    return dict(report,**result)

def add_policy_arguments(parser):
    parser.add_argument('--integrity-policy',choices=('tolerant','strict'),default='tolerant',help='alert policy only; strict alerts on any corruption, neither policy vetoes usable publication')
    parser.add_argument('--max-corrupt-fraction',type=float,default=0.0001,help='corrupt-fraction QA alert threshold, not a publication limit')
    parser.add_argument('--max-corrupt-frames',type=int,default=10)
    parser.add_argument('--max-consecutive-corrupt-frames',type=int,default=1)

def policy_from_args(args):
    return CorruptionPolicy(args.integrity_policy,args.max_corrupt_fraction,args.max_corrupt_frames,args.max_consecutive_corrupt_frames)


def aggregate_status(records, *, hard_failure=False):
    """Warnings never hide a hard failure; cancelled/empty sessions are not clips."""
    if hard_failure or any(r.get('session_status')==FAILED or r.get('integrity_status')==FAILED for r in records):return FAILED
    if any(r.get('session_status')==WARNINGS or r.get('integrity_status')==WARNINGS for r in records):return WARNINGS
    return CLEAN
