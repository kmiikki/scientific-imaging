"""English, terminal-only setup. Queries hardware capabilities; never opens frames."""
from copy import deepcopy
from pathlib import Path
import math
import sys
from tlcam.config import validate, preflight_output
from capture_common.values import ConfigError, human_time, nominal_time, number, seconds
from camera_shared.backends.usb import camera_usb as usb
from camera_shared.camera_common import validate_filename_part
from camera_shared.control_prompts import numeric_spec
from capture_common.prompts import Prompts, choose_index
from capture_common.values import compact_number








def finish_setup(resolved,s,ui,write):
    warnings,deferred=validate(s)
    try:preflight_output(s['output'],force=resolved.force)
    except ConfigError as exc:
        # Only an existing image range may be overridden; path errors remain fatal.
        if 'Output range contains' not in str(exc):raise
        write(str(exc))
        ui.set('_force',False)
        allowed=ui.yes('_force','Overwrite existing images as they are saved (-f) (y/n)',False)
        s.pop('_force')
        if not allowed:raise ConfigError('Existing image range protected. Choose a new directory or explicitly use -f.')
        resolved.force=True
    resolved.settings=s;resolved.warnings=warnings;resolved.deferred=deferred
    return resolved


def setup(resolved,*,locked=None,read=input,write=print):
    s=deepcopy(resolved.settings)
    ui=Prompts(s,locked,read,write)
    write('tlcam-usb.py — interactive setup\n\nCurrent directory:')
    write(str(Path.cwd()))
    write('\nCamera')
    cameras=usb.discover_cameras()
    if not cameras:raise ConfigError('No USB capture camera found. On Linux, check v4l2-ctl and device permissions.')
    selector=s['camera']['selector']
    if locked and locked.get('camera',{}).get('selector'):
        from camera_shared.backends.usb.acquisition import select_camera
        camera=select_camera(selector)
        write(f"Selected: {camera.get('name')} ({camera.get('key')})")
    else:
        matching=[i for i,c in enumerate(cameras) if selector and all(str(c.get(k))==str(v) for k,v in selector.items())]
        idx=choose_index(ui,'Camera',[f"{c.get('name')} — {c.get('key')} — {(c.get('device') or c.get('instance_id') or '')}" for c in cameras],matching[0] if len(matching)==1 else 0)
        camera=cameras[idx]
    selected={k:str(camera[k]) for k in ('key','serial','by_id','instance_id') if camera.get(k)}
    if camera.get('device') is not None:selected['device']=str(camera['device'])
    s['camera']['selector']=selected
    setup_mode=ui.choice('_setup_mode','Setup mode',['manual','auto'],'manual')
    s.pop('_setup_mode')
    auto_setup=setup_mode=='auto'
    cs=s['camera']['settings'];cs['name']=camera.get('name') or 'USB camera'
    modes=[]
    for m in usb.get_modes(camera):
        if not all(k in m for k in ('width','height','pixel_format')):continue
        for fps in m.get('fps',[]):
            mode=(m['width'],m['height'],m['pixel_format'],float(fps))
            if mode not in modes:modes.append(mode)
    def permitted(m):
        constraints={'camera.settings.resolution.width':m[0],'camera.settings.resolution.height':m[1],
                     'camera.settings.stream.fourcc':m[2],'camera.settings.stream.fps':m[3]}
        return all(not ui.explicit(k) or ui.get(k)==v for k,v in constraints.items())
    if modes:
        modes=[m for m in modes if permitted(m)]
        if not modes:raise ConfigError('No camera mode matches explicit command-line mode settings.')
        existing=(cs.get('resolution',{}).get('width'),cs.get('resolution',{}).get('height'),cs.get('stream',{}).get('fourcc'),cs.get('stream',{}).get('fps'))
        format_rank={'MJPG':3,'YUYV':2,'M420':1}
        # max keeps the first listed entry on a complete tie; do not reorder modes.
        recommended=max(range(len(modes)),key=lambda i:(modes[i][0]*modes[i][1],modes[i][3],format_rank.get(modes[i][2],0)))
        default=next((i for i,m in enumerate(modes) if m==existing),recommended)
        if auto_setup:
            idx=default
            write(f'Capture mode (auto): {modes[idx][0]} x {modes[idx][1]}, {modes[idx][2]}, {modes[idx][3]:g} fps')
        else:
            write('\nCapture mode')
            idx=choose_index(ui,'Mode',[f'{w} x {h}, {fmt}, {fps:g} fps' for w,h,fmt,fps in modes],default,show_recommended=True)
        w,h,fmt,fps=modes[idx]
        cs.update(resolution=dict(width=w,height=h),stream=dict(fourcc=fmt,fps=fps))
    else:
        if auto_setup:
            cs.setdefault('resolution',dict(width=1920,height=1200))
            cs.setdefault('stream',dict(fourcc='YUYV',fps=30))
            write('Capture mode (auto, driver verification required): '
                  f"{cs['resolution']['width']} x {cs['resolution']['height']}, "
                  f"{cs['stream']['fourcc']}, {cs['stream']['fps']:g} fps")
        else:
            write('Mode list unavailable. Enter an explicit mode; the camera will verify it before capture.')
        if not auto_setup:
            ui.numeric('camera.settings.resolution.width','Width',1920,minimum=1,integer=True)
            ui.numeric('camera.settings.resolution.height','Height',1200,minimum=1,integer=True)
            def fourcc(x):
                if len(x)!=4:raise ValueError('FourCC must contain four characters')
                return x.upper()
            ui.ask('camera.settings.stream.fourcc','FourCC','YUYV',fourcc)
            ui.numeric('camera.settings.stream.fps','Stream FPS',30,minimum=.001)
    if auto_setup:
        # Keep resolved CLI/configuration defaults for output and scheduling.
        # In particular, never silently discard a user-supplied schedule.
        # Auto setup changes only the two requested camera modes and avoids
        # applying a stale manual gain/CT from a camera baseline.
        exp=cs.get('exposure',{})
        if not ui.explicit('camera.settings.exposure.auto'):
            cs['exposure']={'auto':True}
        elif exp.get('auto') is False and 'exposure_ms' not in exp:
            exp['exposure_ms']=20
        if ui.explicit('camera.settings.exposure.gain'):
            cs['exposure']['gain']=exp['gain']
        if not ui.explicit('camera.settings.white_balance.auto'):
            cs['white_balance']={'auto':True}
        elif cs.get('white_balance',{}).get('auto') is False:
            wb=cs['white_balance']
            if not ('ct_k' in wb or {'rgain','bgain'}<=set(wb)):
                raise ConfigError('Auto setup cannot infer manual white balance: supply --ct or use automatic AWB.')
        if not ui.explicit('camera.settings.exposure.gain'):
            cs['exposure'].pop('gain',None)
        if not ui.explicit('camera.settings.exposure.gain_auto'):
            cs['exposure'].pop('gain_auto',None)
        if not ui.explicit('capture.auto_start_capture'):
            s['capture']['auto_start_capture']=False
        if not ui.explicit('preview.enabled'):
            s['preview']['enabled']=True
        if not ui.explicit('output.datetime_dir'):
            s['output']['datetime_dir']=True
        write('Auto setup: automatic exposure and automatic white balance; other settings use resolved defaults.')
        return finish_setup(resolved,s,ui,write)
    write('\nExposure and white balance')
    if sys.platform.startswith('linux'):
        controls=usb.get_controls(camera)
        from camera_shared.backends.usb.camera_capture_usb import control_names
        names=control_names(controls)
        exp=controls.get(names['exposure'],{})
        ct=controls.get(names['ct'],{})
        gain=controls.get(names['gain'],{})
        r=controls.get(names['r'],{});b=controls.get(names['b'],{})
        exposure_min=exp.get('min',1)/10;exposure_max=exp.get('max',10000000)/10
    else:
        from camera_shared.backends.usb import camera_usb_windows as win
        controls=win.get_control_capabilities(camera)
        exp=controls.get('exposure',{});ct=controls.get('white_balance_temperature',{});gain=controls.get('gain',{})
        if ct and 'caps' in ct and not int(ct['caps'])&1:ct={}
        if gain and 'caps' in gain and not int(gain['caps'])&1:gain={}
        r=b={}
        # DirectShow exposure values are log2(seconds), not milliseconds.
        exp={k:win.exposure_raw_to_ms(exp[k]) for k in ('min','max','default','default_value','value') if k in exp}
        exposure_min=exp.get('min',.001);exposure_max=exp.get('max')
    auto=ui.yes('camera.settings.exposure.auto','Auto exposure (y/n)',False)
    if not auto:
        spec=numeric_spec('Exposure time',exp,unit='ms',fallback=20,minimum=1 if sys.platform.startswith('linux') else .001,scale=.1 if sys.platform.startswith('linux') else 1)
        if sys.platform.startswith('linux'):
            from camera_shared.backends.usb.exposure_quirks import select_exposure_mapping
            mapping=select_exposure_mapping(camera,controls)
            if mapping is not None:
                if mapping.active:
                    spec['step']=None
                    write('Manual exposure requests will snap to the nearest LifeCam V4L2 setting (ties: lower).')
                else:write(mapping.reason)
        ui.numeric('camera.settings.exposure.exposure_ms',**spec)
    if gain:
        ui.numeric('camera.settings.exposure.gain',**numeric_spec('Gain',gain,unit='native units',fallback=0),integer=True)
    elif not ui.explicit('camera.settings.exposure.gain'):
        cs['exposure'].pop('gain',None)
    awb=ui.yes('camera.settings.white_balance.auto','Auto white balance (y/n)',not bool(ct or (r and b)))
    wb=cs['white_balance']
    if not awb:
        methods=(['ct'] if ct else [])+(['gains'] if r and b else [])
        if not methods:raise ConfigError('No supported manual white-balance controls were found. Enable AWB with --awb.')
        method=(ui.choice('camera.settings.white_balance.manual_mode','Manual white balance',methods,methods[0])
                if len(methods)>1 else ui.set('camera.settings.white_balance.manual_mode',methods[0]))
        if method=='ct':
            ui.numeric('camera.settings.white_balance.ct_k',**numeric_spec('Color temperature',ct,unit='K',fallback=5000,minimum=1),integer=True)
            wb.pop('rgain',None);wb.pop('bgain',None)
        else:
            for field,control in (('rgain',r),('bgain',b)):
                ui.numeric('camera.settings.white_balance.'+field,**numeric_spec(field,control,unit='native units',minimum=1),integer=False)
            wb.pop('ct_k',None)
    write('\nImage and ROI')
    if resolved.roi_status is None:
        from camera_shared.config_discovery import select_roi
        size=s['camera']['settings'].get('resolution',{})
        if size:
            chosen=select_roi(size['width'],size['height'],start=resolved.start_dir,embedded=s['roi'])
            s['roi']=chosen.data;resolved.roi_status=chosen.summary()
            if chosen.reason:write('ROI: '+chosen.reason)
    if s['roi'] is not None:
        a=s['roi']['roi']['absolute'];write(f"ROI: x={a['x0']}, y={a['y0']}, {a['width']} x {a['height']}")
        if not ui.explicit('roi'):
            # Keep the temporary answer out of the replay document.
            ui.set('_use_roi',True)
            if not ui.yes('_use_roi','Use this ROI (y/n)',True):s['roi']=None
            s.pop('_use_roi')
    def rotation(x):
        value=int(x)
        if value not in (0,90,180,270):raise ValueError('choose 0, 90, 180 or 270')
        return value
    ui.ask('camera.settings.transforms.rotate','Rotation (0/90/180/270)',0,rotation)
    ui.choice('output.format','Image format',['jpg','png'],'jpg')
    if s['output']['format']=='jpg':ui.numeric('output.jpeg_quality','JPEG quality',90,minimum=1,maximum=100,integer=True)
    write('\nOutput')
    def path(x):
        if not x:raise ValueError('path must not be empty')
        return str(Path(x).expanduser().resolve())
    ui.ask('output.base_dir','Output base directory',str(Path.cwd()),path)
    ui.yes('output.datetime_dir','New datetime directory (y/n)',True)
    for field,label in (('name','Session name (optional)'),('prefix','Image prefix (optional)')):
        def part(x,field=field):validate_filename_part(x,field);return x
        ui.ask('output.'+field,label,'',part)
    ui.ask('output.artist','Artist (optional)','')
    while True:
        write('\nTiming and numbering')
        if s['schedule'] is None:
            ui.numeric('capture.interval_s','Interval (seconds)',2,minimum=.000001)
        else:write('Capture schedule loaded; its events determine active capture periods.')
        ui.numeric('output.digits','Number of digits',4,minimum=1,maximum=6,integer=True)
        ui.numeric('output.first_number','First image number',1,minimum=0,maximum=10**s['output']['digits']-1,integer=True)
        ui.choice('capture.timing_mode','Timing policy',['adaptive','strict'],'adaptive')
        if s['capture']['timing_mode']=='adaptive':ui.numeric('capture.adaptive_limit','Adaptive overrun limit (cycles)',3,minimum=1,integer=True)
        count=10**s['output']['digits']-s['output']['first_number']
        interval=s['capture']['interval_s']
        if interval is not None and s['schedule'] is None:
            span=(count-1)*interval
            readable=nominal_time(span)
            write(f'\nImage-number limit at {interval:g} s interval:')
            write(f'  {seconds(span).normalize():f} s = {readable} ({count} images).')
            write('  Nominal time from first to last image; overruns and pauses are excluded.\n')
        ui.numeric('capture.duration_s','Requested duration (seconds or unlimited)',None,minimum=.000001,optional=True)
        if s['capture']['duration_s'] is not None:
            duration=s['capture']['duration_s'];write(f'Requested duration: {seconds(duration).normalize():f} s ({human_time(duration)})')
        ui.numeric('capture.max_frames','Maximum images (number or unlimited)',None,minimum=1,integer=True,optional=True)
        if interval is not None and s['schedule'] is None and s['capture']['duration_s'] is not None:
            effective_count=min(count,s['capture']['max_frames']) if s['capture']['max_frames'] is not None else count
            effective_span=(effective_count-1)*interval
            if s['capture']['duration_s']>effective_span:
                write('Warning: requested duration exceeds the nominal image capacity '
                      f'({seconds(effective_span).normalize():f} s). Increase digits/max images or shorten duration.')
        ui.yes('capture.runtime_settle','Settle after runtime camera changes (y/n)',True)
        if ui.yes('_accept_timing','Accept timing and numbering (y/n)',True):
            s.pop('_accept_timing');break
        s.pop('_accept_timing');write('Re-enter timing and numbering.')
    write('\nDisplay and start')
    ui.yes('preview.enabled','Preview (y/n)',True)
    ui.yes('terminal.pretty','Pretty terminal output (y/n)',False)
    ui.yes('capture.auto_start_capture','Auto start capture (y/n)',False)
    return finish_setup(resolved,s,ui,write)
