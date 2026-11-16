#!/usr/bin/env python3
"""Collect paired main/lores and preview/still evidence in a new directory."""
import argparse
import contextlib
import json
import os
from pathlib import Path

import cv2
import numpy as np

from hardware_acceptance import app, check
from rpi_still.rpi_still_deps import roi_camera as rc
from imgcheck.gui import render
from imgcheck.photometry import compare


def save_png(path,pixels):
    if not cv2.imwrite(str(path),pixels):
        raise OSError(f'Failed to write {path}')


def measure(session,folder,display):
    companion=[]
    ref=session.preview(companion=companion.append)
    check(len(companion)==1,'Expected exactly one accepted dual-stream request')
    lores=companion[0]
    size=lores.shape[1],lores.shape[0]
    md=ref.camera_record['frame_metadata']
    # Both images in this first comparison come from the same CompletedRequest.
    resized=cv2.resize(ref.image,size,interpolation=cv2.INTER_AREA)
    diagnostic=compare(resized,lores)
    crops=md.get('ScalerCrops')
    diagnostic['stream_crops']=crops
    diagnostic['geometry']=('per-stream metadata' if crops else 'common main crop; no per-stream readback')
    diagnostic['aspect_equal']=ref.image.shape[1]*size[1]==ref.image.shape[0]*size[0]
    diagnostic['sensor_timestamp_ns']=md['SensorTimestamp']
    (folder/'same-request.json').write_text(json.dumps(diagnostic,indent=2,default=str),encoding='utf8')
    if display:
        window='WYSIWYG | Enter to acquire matching still | Esc to stop'
        canvas,_=render(ref,ref.region,False,'RGB+GRAY',ref.metrics,'Approve stable chart with Enter',
                        session.args,mode='LIVE')
        cv2.imshow(window,canvas)
        try:
            while True:
                k=cv2.waitKey(30)
                if k in (10,13,32):
                    break
                if k==27 or cv2.getWindowProperty(window,cv2.WND_PROP_VISIBLE)<1:
                    raise KeyboardInterrupt
        finally:
            cv2.destroyWindow(window)
    shot=session.take(ref)
    filename,_=session.save()
    save_png(folder/'reference-main.png',ref.image)
    save_png(folder/'same-request-lores.png',lores)
    decoded=cv2.imread(str(filename))
    check(np.array_equal(decoded,np.rot90(shot.image,-session.args.rotate//90)),'Encoded still is not pixel exact')
    result=shot.camera_record['wysiwyg']
    reference=result['reference']
    chart_ok=(reference['p95_y_dn']-reference['p05_y_dn']>=24 and
              reference['low_percent']+reference['high_percent']<80)
    outcome = result['result'] if result['sensor_delta_ns'] is not None else 'inconclusive timing'
    return dict(outcome='inconclusive chart' if not chart_ok else outcome,
                failed=result['failed'],differences=result['absolute_differences'],
                reference_presented=display,lores_diagnostic=diagnostic['result'],
                camera=shot.camera_record['camera'],reference_sensor_ns=md['SensorTimestamp'],
                still_sensor_ns=shot.camera_record['frame_metadata']['SensorTimestamp'],
                sensor_delta_ns=result['sensor_delta_ns'],
                metadata=filename.with_suffix('.json').name,chart_ok=chart_ok)


def run(args):
    if args.display and os.name=='posix' and not(os.getenv('DISPLAY') or os.getenv('WAYLAND_DISPLAY')):
        raise ValueError('A verified desktop session is required for --display')
    cameras=rc.camera_rpi.discover_cameras()
    selected=next((c for c in cameras if c['num']==args.camera),{})
    check(args.model in selected.get('model','').lower(),'Camera index/model mismatch')
    root=args.out.resolve()
    root.mkdir(parents=True,exist_ok=False)
    rows=[]
    for rep in range(1,args.repeat+1):
        for us in args.shutters:
            for gain in args.gains:
                folder=root/f'{rep}-{us}-{gain:g}'
                folder.mkdir()
                row={'shutter_us':us,'ag':gain,'rep':rep,'folder':folder.name}
                options=['--camera-id',selected['id'],'--resolution','1280x720','--rotate',str(getattr(args,'rotate',0)),'--shutter',str(us),
                         '--ag',str(gain),'--awbgains',args.awbgains,'--capture','fov','--roi-source','fov',
                         '--output-dir',str(folder)]
                if args.sensor_mode is not None:
                    options.extend(['--sensor-mode',str(args.sensor_mode)])
                if args.model=='imx708':
                    options.extend(['--lens-position',str(args.lens_position)])
                try:
                    with contextlib.chdir(folder):
                        app.run(app.arguments(options),cameras=cameras,
                                gui=lambda s:row.update(measure(s,folder,args.display)))
                except (ValueError,RuntimeError,OSError,cv2.error) as exc:
                    row.update(outcome='error',error=str(exc))
                rows.append(row)
                (root/'results.json').write_text(json.dumps(rows,indent=2,default=str),encoding='utf8')
                print(folder.name,row['outcome'],flush=True)
    return int(any(r['outcome']!='within limits' for r in rows))


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--camera',required=True,type=int)
    p.add_argument('--model',required=True,choices=('imx477','imx708'))
    p.add_argument('--out',required=True,type=Path)
    p.add_argument('--display',action='store_true',help='show actual GUI-rendered source and wait for operator')
    p.add_argument('--repeat',type=int,default=3)
    p.add_argument('--rotate',type=int,choices=(0,90,180,270),default=0,help='clockwise output rotation in degrees')
    p.add_argument('--sensor-mode',type=int)
    p.add_argument('--shutters',nargs='+',type=int,default=[10000,30000,100000,250000,1000000])
    p.add_argument('--gains',nargs='+',type=float,default=[2.,4.])
    p.add_argument('--awbgains',default='1.2,1.8')
    p.add_argument('--lens-position',type=float,default=1.)
    args=p.parse_args()
    if args.repeat<1:
        p.error('--repeat must be positive')
    raise SystemExit(run(args))
