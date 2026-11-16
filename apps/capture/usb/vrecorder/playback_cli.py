#!/usr/bin/env python3
"""Create derived playback JSON and optional timecode-v2 PTS; sources stay unchanged."""
import argparse
from pathlib import Path
import sys

from capture_common.files import atomic_bytes,json_bytes
from .playback import recording_timeline,playback_pts_bytes


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('video',type=Path)
    parser.add_argument('--timing',choices=('auto','pts','average'),default='auto')
    parser.add_argument('--playback-fps',default='25',help='positive number or rational, e.g. 30000/1001')
    parser.add_argument('--requested-fps',help='explicit capture FPS override; otherwise final JSON requested mode')
    parser.add_argument('--allow-uncommitted',action='store_true',help='explicit evidence/legacy override; marked in derived output')
    parser.add_argument('--output',type=Path,help='default NAME.playback.json; never overwrites an existing file')
    parser.add_argument('--write-pts',action='store_true',help='also write NAME.playback.pts in timecode-v2 milliseconds')
    parser.add_argument('--pts-output',type=Path,help='custom PTS path; implies --write-pts; default beside derived JSON')
    args=parser.parse_args(argv)
    output=(args.output or args.video.with_suffix('.playback.json')).resolve()
    source=args.video.resolve()
    pts_output=(args.pts_output or output.with_suffix('.pts')).resolve() if args.write_pts or args.pts_output else None
    protected=(source,source.with_suffix('.pts'),source.with_suffix('.json'))
    if output in protected or pts_output in protected:
        parser.error('derived output must not replace a source video/sidecar/metadata')
    if pts_output==output:parser.error('derived JSON and PTS paths must differ')
    try:
        for target in (output,pts_output):
            if target is not None and (target.exists() or target.is_symlink()):raise FileExistsError(f'output exists: {target}')
        result=recording_timeline(source,timing=args.timing,playback_fps=args.playback_fps,
                                  requested_fps=args.requested_fps,allow_uncommitted=args.allow_uncommitted)
        if pts_output is not None:
            data=playback_pts_bytes(result)
            result['playback_pts_serialization']={'path':str(pts_output),'format':'timecode-v2',
                'units':'ms','decimal_places':6,'rounding':'nearest 0.000001 ms; ties to even; each cumulative timestamp independently',
                'source':'rows.playback_timestamp_ms; exact JSON values unchanged'}
            atomic_bytes(pts_output,data)
        atomic_bytes(output,json_bytes(result))
    except (OSError,ValueError) as exc:
        print('ERROR:',exc,file=sys.stderr);return 1
    print(f"{output}: timing={result['timing_selected']}, frames={result['frames']}, scale={result['scale_factor']}")
    if pts_output is not None:print(f'Playback PTS: {pts_output}')
    if result['fallback_reason']:print('FALLBACK:',result['fallback_reason'],file=sys.stderr)
    if result['publication_warning']:print(result['publication_warning'],file=sys.stderr)
    return 0


if __name__=='__main__':raise SystemExit(main())
