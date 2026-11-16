"""Additive playback timeline; never modifies capture files or lifecycle state."""
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import json
from pathlib import Path
import subprocess

from capture_common.files import read_json
from copy import deepcopy
from .integrity import SUCCESS_STATUSES,WARNINGS


def rational(value, name, *, positive=False):
    try:
        if isinstance(value, bool):raise ValueError()
        result = Fraction(str(value))
    except (ValueError, ZeroDivisionError, TypeError):
        raise ValueError(f'{name} must be a finite number') from None
    if positive and result <= 0:raise ValueError(f'{name} must be positive')
    return result


def validate_pts(values, frames):
    if len(values) != frames:raise ValueError(f'PTS count {len(values)} != frame count {frames}')
    pts = [rational(v, 'PTS') for v in values]
    if any(v < 0 for v in pts):raise ValueError('negative PTS')
    if any(b < a for a,b in zip(pts,pts[1:])):raise ValueError('decreasing PTS')
    return pts


def read_pts(path):
    values = []
    with Path(path).open(encoding='utf-8-sig') as stream:
        if stream.readline().strip() != '# timecode format v2':raise ValueError('invalid PTS header')
        for line_number,line in enumerate(stream,2):
            raw=line.strip()
            if not raw or raw.startswith('#'):continue
            try:value=Decimal(raw)
            except InvalidOperation:raise ValueError(f'invalid PTS line {line_number}') from None
            if not value.is_finite():raise ValueError(f'non-finite PTS line {line_number}')
            values.append(Fraction(value))
    return values


def derive_timeline(*, pts, frames, requested_fps, playback_fps=25, timing='auto',
                    span_ms=None, pts_error=None, observed_pts=None):
    """Pure API. span_ms is first-frame-to-last-frame, NEVER container duration.

    Fractions avoid cumulative rounding. Rows use outgoing intervals; last is null.
    observed_pts, if supplied, is independently verified final packet timing.
    """
    if timing not in ('auto','pts','average'):raise ValueError('timing must be auto, pts or average')
    if isinstance(frames,bool) or not isinstance(frames,int) or frames < 1:raise ValueError('at least one frame required')
    capture=rational(requested_fps,'requested FPS',positive=True)
    playback=rational(playback_fps,'playback FPS',positive=True);scale=capture/playback
    valid=None;reason=pts_error
    if reason is None:
        if pts is None:reason='PTS sidecar missing'
        else:
            try:valid=validate_pts(pts,frames)
            except ValueError as exc:reason=str(exc)
    if timing=='pts' and valid is None:raise ValueError('PTS timing required: '+str(reason))
    selected='pts' if timing!='average' and valid is not None else 'average'
    source=valid
    if source is None and observed_pts is not None:source=validate_pts(observed_pts,frames)
    if valid is not None:
        span=valid[-1]-valid[0];duration_source='validated-sidecar-first-to-last-PTS'
    elif span_ms is not None:
        span=rational(span_ms,'first-to-last span');duration_source='explicit-first-to-last-span'
    else:raise ValueError('average fallback requires a reliable first-to-last span')
    if span<0 or (frames==1 and span!=0):raise ValueError('invalid first-to-last span')
    uniform=span/(frames-1) if frames>1 else None
    rows=[]
    for i in range(frames):
        interval=(source[i+1]-source[i]) if source is not None and i+1<frames else None
        used=(valid[i+1]-valid[i]) if selected=='pts' and i+1<frames else uniform if i+1<frames else None
        stamp=(valid[i]-valid[0])*scale if selected=='pts' else i*(uniform or 0)*scale
        rows.append(dict(source_index=i,source_pts_ms=str(source[i]) if source is not None else None,
                         source_interval_ms=str(interval) if interval is not None else None,
                         timing_interval_ms=str(used) if used is not None else None,
                         playback_interval_ms=str(used*scale) if used is not None else None,
                         playback_timestamp_ms=str(stamp)))
    return dict(schema='vrecorder-derived-playback-timeline-v1',units='ms',
                numeric_encoding='exact rational strings (integer or numerator/denominator)',
                timing_requested=timing,timing_selected=selected,
                fallback_reason=reason if timing=='auto' and valid is None else None,
                pts_validation_error=reason,requested_capture_fps=str(capture),reference_playback_fps=str(playback),
                scale_factor=str(scale),frames=frames,intervals=frames-1,
                source_first_to_last_ms=str(span),duration_source=duration_source,
                playback_first_to_last_ms=str(span*scale),
                average_interval_ms=str(uniform) if selected=='average' and uniform is not None else None,
                duplicate_source_intervals=sum(a==b for a,b in zip(source,source[1:])) if source is not None else None,
                source_index_semantics='recorded packet/frame order; not V4L2 sequence/cycle',
                sensor_exposure_start=False,rows=rows)


def probe_video(path,timeout=120):
    """FFV1: one video packet/frame, no reordering. No pixel decoding/remux."""
    def run(args):
        try:
            result=subprocess.run(['ffprobe','-v','error','-select_streams','v:0',*args,str(path)],
                                  capture_output=True,text=True,timeout=timeout)
        except subprocess.TimeoutExpired:raise ValueError('ffprobe timeout') from None
        if result.returncode or result.stderr.strip():raise ValueError('ffprobe failed: '+result.stderr.strip())
        return result.stdout
    info=json.loads(run(['-show_streams','-show_entries','stream=codec_name,time_base','-of','json']))
    streams=info.get('streams',[])
    if len(streams)!=1 or streams[0]['codec_name']!='ffv1':raise ValueError('playback packet/frame mapping requires FFV1 video')
    text=run(['-show_packets','-show_entries','packet=pts_time','-of','csv=p=0'])
    pts=[rational(line.strip(),'final packet PTS')*1000 for line in text.splitlines() if line.strip()]
    if not pts:raise ValueError('video has no timestamped packets')
    # Check original order; then match recorder sidecar's first-packet-relative origin.
    if any(b<a for a,b in zip(pts,pts[1:])):raise ValueError('final packet PTS decreases')
    origin=pts[0];relative=[p-origin for p in pts]
    return dict(pts_ms=relative,frames=len(relative),span_ms=relative[-1],time_base=streams[0]['time_base'])


def recording_timeline(video, *, timing='auto', playback_fps=25, requested_fps=None,
                       allow_uncommitted=False, probe=probe_video):
    video=Path(video).resolve()
    if not video.is_file():raise ValueError(f'video missing: {video}')
    evidence=video.name.endswith(('.live.mkv','.candidate.mkv'))
    metadata_path=video.with_suffix('.json');doc={};metadata_error=None
    try:doc=read_json(metadata_path)
    except ValueError as exc:metadata_error=str(exc)
    if not isinstance(doc,dict):raise ValueError('recording metadata must be an object')
    for key in ('session','capture','capture_context','recording_result','pts'):
        if key in doc and not isinstance(doc[key],dict):raise ValueError(f'metadata {key} must be an object')
    statuses=[s for s in (doc.get('session_status'),doc.get('session',{}).get('status')) if s is not None]
    errors=any(doc.get(k) for k in ('error','metadata_write_error','commit_error','uncommitted')) or doc.get('recording_result',{}).get('error')
    integrity=doc.get('integrity')
    if integrity is not None and not isinstance(integrity,dict):raise ValueError('metadata integrity must be an object')
    errors=errors or (integrity is not None and integrity.get('status')=='failed')
    if WARNINGS in statuses and (not integrity or integrity.get('status')!=WARNINGS):errors=True
    committed=bool(statuses) and all(s in SUCCESS_STATUSES for s in statuses) and not errors and not evidence and not metadata_error
    if not committed and not allow_uncommitted:
        raise ValueError(f'not a published completed recording: statuses={statuses}, evidence={evidence}, error={metadata_error or errors}')
    fps_source='explicit CLI/API'
    if requested_fps is None:
        mode=doc.get('capture_context',{}).get('requested_mode') or doc.get('capture',{}).get('fixed_mode')
        if not isinstance(mode,list) or len(mode)!=4:raise ValueError('requested capture FPS unavailable; supply --requested-fps')
        requested_fps=mode[3];fps_source='final JSON requested mode'
    observed=probe(video);frames=observed['frames']
    declared=doc.get('pts',{}).get('frames')
    if declared is not None and declared!=frames:raise ValueError('final JSON/video frame count mismatch')
    pts=None;pts_error=None;sidecar=video.with_suffix('.pts')
    try:
        pts=validate_pts(read_pts(sidecar),frames)
        if pts!=observed['pts_ms']:raise ValueError('sidecar PTS differs from final packet PTS')
    except (OSError,ValueError) as exc:pts=None;pts_error=str(exc)
    result=derive_timeline(pts=pts,frames=frames,requested_fps=requested_fps,playback_fps=playback_fps,
                           timing=timing,span_ms=observed['span_ms'],pts_error=pts_error,observed_pts=observed['pts_ms'])
    if pts is None:result['duration_source']='ffprobe-final-video-packet-first-to-last-PTS'
    result.update(source_video=str(video),source_pts_sidecar=str(sidecar),source_metadata=str(metadata_path),
                  committed_input=bool(committed),allow_uncommitted=allow_uncommitted,
                  source_spatial=deepcopy(doc.get('spatial')),source_integrity=deepcopy(integrity),integrity_warning=bool(integrity and integrity.get('status')==WARNINGS),
                  publication_warning=None if committed else 'EXPLICIT OVERRIDE: uncommitted/evidence input; not certified completed',
                  frame_count_source='ffprobe finalized FFV1 video packet count (one packet/frame)',
                  requested_fps_source=fps_source,container_time_base=observed.get('time_base'))
    return result


def playback_pts_bytes(timeline):
    """Serialize existing cumulative timestamps; nearest 0.000001 ms, ties-even.

    Integer arithmetic rounds each absolute timestamp exactly once. Never sum
    rounded intervals or recalculate the mapping from capture FPS/source PTS.
    """
    rows=timeline['rows']
    if len(rows)!=timeline['frames']:raise ValueError('playback row/frame count mismatch')
    lines=['# timecode format v2'];previous=None
    for row in rows:
        stamp=rational(row['playback_timestamp_ms'],'playback timestamp')
        if stamp<0 or (previous is not None and stamp<previous):raise ValueError('invalid playback timestamp order')
        previous=stamp
        ticks,remainder=divmod(stamp.numerator*1_000_000,stamp.denominator)
        if 2*remainder>stamp.denominator or (2*remainder==stamp.denominator and ticks%2):ticks+=1
        whole,fraction=divmod(ticks,1_000_000)
        lines.append(f'{whole}.{fraction:06d}')
    return ('\n'.join(lines)+'\n').encode('ascii')
