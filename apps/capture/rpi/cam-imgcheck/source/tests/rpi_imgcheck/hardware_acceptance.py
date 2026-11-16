#!/usr/bin/env python3
"""Headless acceptance on the real Pi. Writes only into a new result directory."""
import argparse
import contextlib
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
from time import perf_counter_ns

import cv2
import numpy as np

ROOT=Path(__file__).resolve().parents[2]
RPI=ROOT/'apps/capture/rpi'
sys.path.insert(0,str(RPI))
spec=importlib.util.spec_from_file_location('imgcheck',RPI/'cam-imgcheck.py')
app=importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def run(args):
    from rpi_still.rpi_still_deps import roi_camera as rc
    cameras=rc.camera_rpi.discover_cameras()
    selected=next((c for c in cameras if c['num']==args.camera),{})
    check(args.model in selected.get('model','').lower(),f'Camera index/model mismatch: {selected}')
    out=args.out.resolve()
    out.mkdir(exist_ok=False,parents=True)
    rows=[]
    def experiment(name,options,level='C'):
        root=out/name
        cwd=root/'p'/'c'
        cwd.mkdir(parents=True)
        roi_path={'C':cwd,'P':cwd.parent,'GP':root}[level]/'roi.json'
        shutil.copyfile(ROOT/'examples/cam-imgcheck/roi.json',roi_path)
        initial=roi_path.read_bytes()
        options=['--camera-id',selected['id'],'--resolution','1280x720','--rotate',str(getattr(args,'rotate',0)),'--output-dir',str(root/'images'),*options]
        if args.sensor_mode is not None:
            options.extend(['--sensor-mode',str(args.sensor_mode)])
        row={'case':name,'roi_level':level,'options':options}
        def acquire(session):
            start=perf_counter_ns()
            shot=session.take()
            shot.timing.update(display_ns=None,gui_event_ns=None,cycle_ns=perf_counter_ns()-start)
            filename,timing=session.save()
            record=json.loads(filename.with_suffix('.json').read_text(encoding='utf8'))
            x,y,w,h=record['saved_xywh']
            rotation=getattr(args,'rotate',0)
            truth=np.rot90(shot.image[y:y+h,x:x+w],-rotation//90)
            check(record['rotation_cw_degrees']==rotation,'Rotation metadata mismatch')
            check(record['saved_size']==[truth.shape[1],truth.shape[0]],'Saved dimensions mismatch')
            decoded=cv2.imread(str(filename),cv2.IMREAD_COLOR)
            check(np.array_equal(decoded,truth),'PNG differs from main-stream frame slice')
            check(record['image_sha256']==hashlib.sha256(filename.read_bytes()).hexdigest(),'Digest mismatch')
            check(Path(session.regions.json.path)==roi_path,'Wrong ROI source file')
            check(record['roi']['source']==session.regions.active.source,'Snapshot ROI mismatch')
            check(record['analysis']['pixels']==shot.region.xywh[2]*shot.region.xywh[3],'Wrong analysis size')
            check(all(sum(v)==record['analysis']['pixels'] for v in record['analysis']['histogram'].values()),'Bad histogram sum')
            check(record['sensor_timestamp_ns']>0,'No sensor timestamp')
            check(roi_path.read_bytes()==initial,'roi.json changed')
            row.update(image=str(filename.relative_to(out)),timing_ns=timing,
                       camera=record['camera']['camera'],exposure=record['camera']['exposure'],
                       af=record['camera']['af'],af_window=record['camera']['af_window'],
                       roi=shot.region.xywh,sharpness=shot.metrics['sharpness'])
        try:
            with contextlib.chdir(cwd):
                app.run(app.arguments(options),cameras=cameras,gui=acquire)
            row['result']='pass'
        except Exception as exc:
            row.update(result='fail',error=f'{type(exc).__name__}: {exc}')
        rows.append(row)
        print(name,row['result'],row.get('error',''),flush=True)
        (out/'results.json').write_text(json.dumps(rows,indent=2,default=str),encoding='utf8')

    experiment('automatic',['--ae','--awb','--roi-source','fov'])
    experiment('manual-roi',['--roi-px','11,9,123,97','--shutter','20000','--ag','2','--awbgains','1.2,1.8'],'P')
    for rep in range(1,args.repeat+1):
        for us in (10000,30000,100000,250000,1000000):
            for source in ('fov','json'):
                experiment(f'{rep}-{us}-{source}',['--roi-source',source,'--shutter',str(us),'--ag','2','--awb'],'GP')
    if args.model=='imx708':
        for name,flags in [('single',['--af-mode','auto']),('continuous',['--af-mode','continuous']),
                           ('manual',['--lens-position','1.0']),('locked',['--af-lock'])]:
            experiment('focus-'+name,['--roi-source','json',*flags])
    else:
        try:
            with contextlib.chdir(out):
                app.run(app.arguments(['--camera',str(args.camera),'--af-lock','--once','--output-dir',str(out/'unexpected')]),
                        cameras=cameras)
        except rc.ROICameraError as exc:
            rows.append({'case':'reject-af','result':'pass' if 'no AF/LensPosition support' in str(exc) else 'fail','detail':str(exc)})
        else:
            rows.append({'case':'reject-af','result':'fail','detail':'Fixed-focus camera accepted --af-lock'})
    (out/'results.json').write_text(json.dumps(rows,indent=2,default=str),encoding='utf8')
    return int(any(r['result']!='pass' for r in rows))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--camera',required=True,type=int)
    p.add_argument('--model',required=True,choices=('imx477','imx708'))
    p.add_argument('--out',required=True,type=Path)
    p.add_argument('--rotate',type=int,choices=(0,90,180,270),default=0,help='clockwise output rotation in degrees')
    p.add_argument('--sensor-mode',type=int)
    p.add_argument('--repeat',type=int,default=1)
    args=p.parse_args()
    if args.repeat<1:
        p.error('--repeat must be positive')
    sys.exit(run(args))
