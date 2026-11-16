#!/usr/bin/env python3
"""Strict pixel/container correctness diagnostic; separate from tolerant publication policy."""
import argparse
import json
from pathlib import Path
import subprocess
from fractions import Fraction


def vint(stream,keep=False):
    first=stream.read(1)
    if not first:return None
    first=first[0];mask=128;n=1
    while not first&mask and n<8:mask>>=1;n+=1
    rest=stream.read(n-1)
    if len(rest)!=n-1:raise ValueError('truncated EBML')
    value=int.from_bytes(bytes([first if keep else first&(mask-1)])+rest,'big')
    return value,n


def elements(path):
    result=[]
    with path.open('rb') as f:
        end=path.stat().st_size
        while f.tell()<end:
            tag=vint(f,True);size=vint(f)
            if not tag or not size:break
            start=f.tell();length=size[0]
            if tag[0]==0x18538067:continue  # enter Segment, skip children by size
            result.append(dict(id=hex(tag[0]),offset=start,size=length))
            f.seek(min(end,start+length))
    return result


def pixel_hash(path,point,seek):
    args=['ffmpeg','-v','error','-copyts','-threads','1']
    if seek:args+=['-ss',str(point)]
    args+=['-i',str(path)]
    if not seek:args+=['-vf',f'select=gte(t\\,{point})']
    args+=['-frames:v','1','-fps_mode','passthrough','-enc_time_base','1:1000000','-f','framemd5','-']
    p=subprocess.run(args,capture_output=True,text=True,check=True,timeout=180)
    rows=[x for x in p.stdout.splitlines() if not x.startswith('#')]
    if len(rows)!=1:raise ValueError('seek did not produce one frame')
    fields=rows[0].split(',')
    return dict(pts_s=int(fields[2])/1000000,hash=fields[-1].strip())


def validate(path,decode=True,player=False):
    p=subprocess.run(['ffprobe','-v','error','-show_format','-show_streams','-of','json',str(path)],capture_output=True,text=True,check=True,timeout=180)
    if p.stderr.strip():raise ValueError(p.stderr)
    info=json.loads(p.stdout);duration=float(info['format']['duration']);entries=elements(path)
    result=dict(path=str(path.resolve()),duration=duration,stream=info['streams'][0],
        cues=[x for x in entries if x['id']=='0x1c53bb6b'],seekhead=[x for x in entries if x['id']=='0x114d9b74'])
    metadata=path.with_suffix('.json')
    if metadata.exists():
        doc=json.loads(metadata.read_text());result['recording_integrity']=doc.get('integrity')
        if 'pts' in doc:
            last=doc['pts']['first_to_last_ms']/1000;fps=doc.get('capture_context',{}).get('requested_mode',[0,0,0,30])[-1]
            result['pts_first_to_last_s']=last;result['duration_minus_last_packet_s']=duration-last
            if not -.001<=duration-last<=max(.002,2/fps):raise ValueError('container duration inconsistent with final packet PTS')
    if not result['cues'] or not result['seekhead']:raise ValueError('missing Cues / SeekHead')
    checker=Path(__file__).parent/'native'/'ffv1_crc'
    if info['streams'][0]['codec_name']=='ffv1' and checker.exists():
        check=subprocess.run([str(checker),'--assume-v3-ec1',str(path)],capture_output=True,text=True,timeout=180)
        result['packet_crc']=json.loads(check.stdout)
        if check.returncode:raise ValueError('independent FFV1 v3/ec1 packet CRC failure: '+check.stdout)
    result['seek_checks']=[]
    try:seek_tolerance=max(.002,2/float(Fraction(info['streams'][0]['avg_frame_rate'])))
    except (ValueError,ZeroDivisionError):seek_tolerance=.1
    for fraction in (.25,.5,.75):
        point=duration*fraction;a=pixel_hash(path,point,True)
        # -ss is quantized to the input TB. Compare the SAME actual returned PTS,
        # rather than comparing two different adjacent frames around a fractional ms.
        b=pixel_hash(path,a['pts_s'],False)
        result['seek_checks'].append(dict(seconds=point,returned_pts_s=a['pts_s'],indexed_hash=a['hash'],linear_hash=b['hash'],match=a['hash']==b['hash']))
        if a['hash']!=b['hash'] or abs(a['pts_s']-point)>seek_tolerance:
            raise ValueError('indexed seek and linear decode disagree or seek too distant')
    if decode:
        log=path.with_suffix('.validation-decode.log')
        with log.open('wb') as errors:
            r=subprocess.run(['ffmpeg','-v','error','-threads','1','-i',str(path),'-fps_mode','passthrough','-enc_time_base','1:1000000','-f','null','-'],
                stderr=errors,stdout=subprocess.DEVNULL,timeout=180)
        result['decode_returncode']=r.returncode
        if r.returncode or log.stat().st_size:raise ValueError('full decode failed')
    if player:
        r=subprocess.run(['ffplay','-v','error','-ss',str(duration/2),'-t','0.8','-autoexit',str(path)],capture_output=True,text=True,timeout=20)
        result['ffplay_seek_returncode']=r.returncode;result['ffplay_stderr']=r.stderr[-2000:]
        if r.returncode:raise ValueError('ffplay failed')
    return result


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('video',type=Path);p.add_argument('--player',action='store_true');p.add_argument('--skip-decode',action='store_true')
    a=p.parse_args();r=validate(a.video,not a.skip_decode,a.player)
    a.video.with_suffix('.validation.json').write_text(json.dumps(r,indent=2)+'\n');print(json.dumps(r,indent=2))
