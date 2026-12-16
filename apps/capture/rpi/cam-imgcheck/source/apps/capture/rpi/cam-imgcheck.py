#!/usr/bin/env python3
"""Scientific Imaging: inspect and save verified still images from one CSI camera."""
import argparse
import json
import logging
import math
import os
from pathlib import Path
import sys
import traceback
from time import perf_counter_ns


def csv_values(text, count, kind):
    values = tuple(kind(part) for part in text.split(','))
    if len(values) != count or not all(math.isfinite(v) for v in values):
        raise ValueError(f'Expected {count} finite comma-separated values')
    return values


def arguments(argv=None):
    from imgcheck import ISP_NAMES, VERSION
    p = argparse.ArgumentParser(description=__doc__,formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument('--version',action='version',version=f'cam-imgcheck.py {VERSION}')
    p.add_argument('-v','--verbose',action='store_true',help='show configuration, sensor mode and timing details')
    p.add_argument('--debug',action='store_true',help='include verbose output, camera logs and request diagnostics')
    p.add_argument('--list-cameras',action='store_true',help='list detected CSI cameras and exit')
    p.add_argument('-i','--interactive',action='store_true',help='enable the selection menu on a terminal (also opened automatically for multiple CSI cameras)')
    g=p.add_mutually_exclusive_group()
    g.add_argument('--camera',type=int,help='nonnegative reported Picamera2 CSI index')
    g.add_argument('--camera-id',help='exact Picamera2 Id')
    p.add_argument('-c','--config',help='explicit rpicam.json file; otherwise inherit from working directory and parents')
    p.add_argument('--list-modes',action='store_true',help='list selected camera sensor modes and exit')
    p.add_argument('--sensor-mode',type=int,help='zero-based reported index; otherwise largest area, then greatest bit depth')
    p.add_argument('--resolution',metavar='WxH',type=lambda t:csv_values(t.lower().replace('x',','),2,int),help='main width x height in pixels, each >=2 and within mode; otherwise camera configuration or sensor size')
    g=p.add_mutually_exclusive_group()
    g.add_argument('--shutter',type=int,metavar='US',help='manual ExposureTime in integer microseconds, 1..1000000 within mode range; otherwise configuration/AE')
    g.add_argument('--ae','--auto-exposure',action='store_true',help='enable automatic exposure time; may combine with fixed AG')
    p.add_argument('--ag',type=float,help='positive analog gain multiplier within selected camera limits; otherwise configuration or automatic under AE')
    g=p.add_mutually_exclusive_group()
    g.add_argument('--awb','--auto-wb',action='store_true',help='enable automatic white balance; otherwise use configuration or AWB')
    g.add_argument('--awbgains','--colour-gains',metavar='R,B',type=lambda t:csv_values(t,2,float),help='manual positive red,blue multipliers within camera ColourGains range')
    g.add_argument('--awb-lock',action='store_true',help='start AWB, freeze measured R/B gains and verify manually')
    p.add_argument('--lock-controls',action='store_true',help='freeze measured exposure, AG and WB at startup (GUI K)')
    p.add_argument('--isp',action='append',default=[],metavar='NAME=VALUE',help='repeatable scalar within reported camera limits: '+', '.join(ISP_NAMES))
    p.add_argument('--isp-select',choices=ISP_NAMES,help='initial ISP control for ,/.; default first available')
    p.add_argument('--af-mode',choices=('manual','auto','continuous'),help='auto runs one search; absent: continuous on AF cameras, mechanical otherwise')
    p.add_argument('--lens-position',type=float,metavar='D',help='manual lens position in dioptres, >=0 within camera limits')
    p.add_argument('--af-lock',action='store_true',help='single AF search and verified manual lens lock, requires AF hardware')
    p.add_argument('--roi-file',type=Path,help='explicit native ROI JSON (default: C, P, GP)')
    p.add_argument('--roi-px',type=lambda t:csv_values(t,4,int),metavar='X,Y,W,H',help='manual rectangle in main pixels: nonnegative x,y and positive width,height within FOV')
    p.add_argument('--roi-source',choices=('fov','json','manual'),help='select analysis/AF region; otherwise manual, nearest JSON, then FOV')
    p.add_argument('--roi-relative',action='store_true',help='explicitly allow proportional native JSON mapping at identical aspect ratio')
    p.add_argument('--view',choices=('fov','roi'),default='fov',help='initial FOV or active ROI display')
    p.add_argument('--capture',choices=('active','fov','roi'),default='active',help='save active source, full FOV, or explicitly require ROI')
    p.add_argument('--low',type=int,default=0,help='inclusive shadow threshold, 8-bit DN, 0 <= low < high')
    p.add_argument('--high',type=int,default=255,help='inclusive highlight threshold, 8-bit DN, low < high <= 255')
    p.add_argument('--rotate',type=int,choices=(0,90,180,270),default=0,help='clockwise display and saved image rotation in degrees, after native ROI crop')
    p.add_argument('--analysis',choices=('show','hide'),default='hide',help='initial visibility of detailed analysis text; metrics are always computed')
    p.add_argument('--show-keys',action='store_true',help='start with the keyboard guide open (toggle with ?)')
    p.add_argument('--hist-background',choices=('overlay','opaque'),default='overlay',help='background treatment; opaque uses 100 percent')
    p.add_argument('--hist-opacity',type=int,metavar='PERCENT',default=35,help='overlay background coverage, integer percent 0..100; curves independent')
    p.add_argument('--hist-position',choices=('bottom-right','bottom-left','top-left','top-right'),default='bottom-right',help='histogram corner in displayed camera image')
    p.add_argument('--hist-mode',choices=('off','RGB','GRAY','RGB+GRAY'),default='RGB+GRAY',help='channel curves (GRAY is BGR2GRAY on encoded pixels) or hide')
    h=p.add_mutually_exclusive_group()
    h.add_argument('--histogram',action='store_true',help='show selected histogram channels')
    h.add_argument('--hide-histogram',action='store_true',help='start with panel hidden; H restores selected channels')
    p.add_argument('--sharpness-history',action='store_true',help='show the live Laplacian variance graph (GUI Z)')
    p.add_argument('--sharpness-seconds',type=int,default=60,metavar='SECONDS',help='sharpness history duration, 1..300 seconds')
    p.add_argument('--sharpness-scope',choices=('active','fov'),default='active',
                   help='measure the active analysis area or full field (GUI N)')
    p.add_argument('--sharpness-position',choices=('bottom-right','bottom-left','top-left','top-right'),
                   default='top-left',help='sharpness graph corner (GUI 6)')
    p.add_argument('--sharpness-opacity',type=int,metavar='PERCENT',default=76,
                   help='sharpness graph background coverage, 0..100 percent (GUI 4/5)')
    p.add_argument('--display-width',type=int,default=960,help='positive maximum displayed image width in pixels')
    p.add_argument('--display-height',type=int,default=620,help='positive maximum displayed image height in pixels')
    p.add_argument('--output-dir','-o',type=Path,default=Path('.'),help='destination directory for accepted stills and JSON')
    p.add_argument('--prefix',default='img',help='nonempty filename component')
    p.add_argument('--number',type=int,metavar='START',help='nonnegative starting integer; omit for timestamp-only naming')
    p.add_argument('--digits',type=int,default=4,help='minimum number width, 1..128, grows after overflow')
    p.add_argument('--no-datetime',action='store_true',help='omit datetime from filename; requires --number')
    p.add_argument('--format',choices=('png','jpg'),default='png',help='image codec: lossless png or lossy jpg')
    p.add_argument('--quality',type=int,default=95,help='JPEG quality 1..100 (PNG ignores it)')
    p.add_argument('--artist', help='optional image author, or empty to disable artist.txt')
    p.add_argument('--copyright', help='optional image copyright notice')
    p.add_argument('--legacy-copyright', action=argparse.BooleanOptionalAction, default=None,
                   help='use Artist as Copyright when no independent notice is configured')
    p.add_argument('--save-reference',action='store_true',help='save the approved full main display source as a separate evidence PNG')
    g=p.add_mutually_exclusive_group()
    g.add_argument('--start-mode',choices=('live','review'),default='live',help='initial GUI operating mode')
    g.add_argument('--no-live',action='store_const',const='review',dest='start_mode',help='alias for --start-mode review')
    p.add_argument('--preview-mode',choices=('verified','fast'),default='fast',
                   help='LIVE stream: settled main frames or lores with a separate histogram cadence (GUI X)')
    p.add_argument('--ev-step',type=float,default=1/3,help='EXP and AG keyboard step in EV, >0 and <=3')
    p.add_argument('--aperture',type=float,metavar='F',help='positive finite user-reported f-number (metadata only)')
    p.add_argument('--once',action='store_true',help='headless: capture and save one verified still')
    a=p.parse_args(argv)
    a.verbose=a.verbose or a.debug
    a.no_live=a.start_mode=='review'
    if a.once and (a.no_live or a.save_reference):
        p.error('--once cannot review a displayed reference or start in REVIEW')
    if a.lock_controls and (a.ae or a.awb or a.awb_lock or a.shutter is not None or a.ag is not None or a.awbgains):
        p.error('--lock-controls uses measured startup values; omit explicit exposure/WB flags')
    if a.histogram and a.hist_mode=='off':
        p.error('--histogram conflicts with --hist-mode off')
    a.isp_values={}
    for entry in a.isp:
        name,sep,raw=entry.partition('=')
        try:
            value=float(raw)
        except ValueError:
            p.error('--isp requires NAME=VALUE')
        if not sep or not math.isfinite(value) or name not in ISP_NAMES or name in a.isp_values:
            p.error('Invalid or repeated --isp control: '+name)
        a.isp_values[name]=value
    if not 1<=a.sharpness_seconds<=300:
        p.error('--sharpness-seconds requires 1..300')
    if not 0<=a.sharpness_opacity<=100:
        p.error('--sharpness-opacity requires 0..100')
    if not 0<=a.hist_opacity<=100:
        p.error('--hist-opacity requires 0..100')
    if not 0<a.ev_step<=3:
        p.error('--ev-step must be greater than zero and at most 3')
    if a.aperture is not None and not (math.isfinite(a.aperture) and a.aperture>0):
        p.error('--aperture requires a positive finite f-number')
    if a.camera is not None and a.camera<0 or a.sensor_mode is not None and a.sensor_mode<0:
        p.error('Camera and mode indices must be nonnegative')
    if a.shutter is not None and not 1<=a.shutter<=1_000_000:
        p.error('Manual shutter range is 1..1000000 microseconds, subject to sensor mode limits')
    if a.ag is not None and not (math.isfinite(a.ag) and a.ag>0):
        p.error('--ag must be positive and finite')
    if a.awbgains and min(a.awbgains)<=0:
        p.error('Both colour gains must be positive')
    if a.lens_position is not None and not (math.isfinite(a.lens_position) and a.lens_position>=0):
        p.error('LensPosition must be nonnegative and finite')
    if a.lens_position is not None and (a.af_lock or a.af_mode in ('auto','continuous')):
        p.error('--lens-position requires manual focus')
    if a.af_lock and a.af_mode in ('continuous','auto'):
        p.error('--af-lock selects a verified manual lock')
    if not 0<=a.low<a.high<=255 or not 1<=a.quality<=100:
        p.error('Require 0 <= low < high <= 255 and JPEG quality 1..100')
    if a.no_datetime and a.number is None:
        p.error('--no-datetime requires --number START')
    if a.number is not None and a.number<0 or not 1<=a.digits<=128:
        p.error('Use a nonnegative start number and 1..128 minimum digits')
    if not a.prefix or a.prefix in ('.','..') or any(c in a.prefix for c in '/\\\0\n\r'):
        p.error('Prefix must be a nonempty filename component')
    if min(a.display_width,a.display_height)<1:
        p.error('Display dimensions must be positive')
    return a


def select_camera(cameras,args,ask=input):
    if not cameras:
        raise ValueError('No supported CSI camera detected')
    candidates=[c for c in cameras if (args.camera is None or c['num']==args.camera)
                and (args.camera_id is None or c.get('id')==args.camera_id)]
    if not candidates:
        raise ValueError('No matching CSI camera')
    if len(candidates)==1:
        return candidates[0]
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ValueError('Multiple CSI cameras detected; specify --camera or --camera-id for non-interactive use')
    for i,c in enumerate(candidates,1):
        print(f'{i}. {c["model"]}  index={c["num"]}  Id={c["id"]}')
    while True:
        value=ask('Select list entry: ').strip()
        if value.isdecimal() and 1<=int(value)<=len(candidates):
            return candidates[int(value)-1]


def run(args, *, cameras=None, factory=None, gui=None):
    from imgcheck import VERSION

    if args.debug:
        os.environ['LIBCAMERA_LOG_LEVELS'] = '*:DEBUG'
    else:
        os.environ.setdefault('LIBCAMERA_LOG_LEVELS', '*:WARN')
    logger = logging.getLogger('picamera2')
    logger.setLevel(logging.DEBUG if args.debug else logging.WARNING)
    if args.debug and not logger.hasHandlers():
        logger.addHandler(logging.StreamHandler())

    from rpi_still.rpi_still_backend import StillCapture, rc
    from imgcheck.regions import Regions, scaler_crop
    from imgcheck.review import Session, set_isp
    from imgcheck.gui import run_gui
    from camera_shared.image_metadata import resolve_attribution
    if cameras is None:
        cameras=rc.camera_rpi.discover_cameras(index=args.camera, device=args.camera_id)
    if args.list_cameras:
        rc._print_cameras(cameras)
        return
    camera=select_camera(cameras,args)
    cap=StillCapture(camera,factory=factory)
    try:
        if args.list_modes:
            for i,mode in enumerate(cap.modes):
                print(i,json.dumps(rc._diagnostic_json(mode),default=str))
            return
        if not args.once and gui is None and sys.platform.startswith('linux') and not (
                os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY') or os.environ.get('WAYLAND_SOCKET')):
            raise ValueError('No display session; use --once for a headless test')
        mode=rc._choose_mode(cap.modes,args.sensor_mode)
        tree, sources = rc._resolve_config(Path.cwd(), args.config)
        settings = rc._effective_settings(tree, camera['key'])
        if args.ae:
            settings.setdefault('exposure', {})['auto'] = True
        exposure = settings.get('exposure', {})
        if args.shutter is None and not exposure.get('auto', True) and exposure.get('exposure_ms', 20) > 1000:
            raise ValueError('Configured manual exposure exceeds the 1 second limit')
        size=args.resolution or rc._config_resolution(tree,camera['key']) or tuple(mode['size'])
        manual=args.lens_position is not None
        wants_af=bool(args.af_mode or args.af_lock or manual)
        cap.configure(mode,size,settings,wb_mode='auto' if args.awb or args.awb_lock else None,exposure_ms=args.shutter/1000 if args.shutter else None,
                      gain=args.ag,rgain=args.awbgains[0] if args.awbgains else None,
                      bgain=args.awbgains[1] if args.awbgains else None,
                      af_mode='manual' if manual else ('auto' if wants_af else None),
                      lens_position=args.lens_position)
        lo,hi=cap.exposure_limits
        cap.exposure_limits=(lo,min(hi,1_000_000))
        if cap.exposure_limits[1]<lo:
            raise ValueError('Mode has no supported shutter in the v0.1 range')
        if args.isp_select and args.isp_select not in cap.controls:
            raise ValueError(f'Camera lacks selected ISP control {args.isp_select}')
        isp_values={name:set_isp(cap,name,v) for name,v in args.isp_values.items()}
        cap.start()
        cap.read(record_preview=False)
        if args.awb_lock or args.lock_controls:
            md=cap.metadata
            gains=md.get('ColourGains')
            if gains is None:
                raise ValueError('Missing measured ColourGains for lock')
            if args.lock_controls:
                if not md.get('ExposureTime') or not md.get('AnalogueGain'):
                    raise ValueError('Missing measured exposure/gain for lock')
                cap.fixed_gain=md['AnalogueGain']
                cap.set_exposure(md['ExposureTime']/1000)
            cap.set_white_balance(False,*gains,verify=False)
            cap.read(record_preview=False)
        regions=Regions(size,manual=args.roi_px,relative=args.roi_relative,file=args.roi_file,
                        source=args.roi_source,camera_id=camera.get('id'),camera_model=camera.get('model'),camera_crop=scaler_crop(cap.metadata))
        print(f'Cam-imgcheck {VERSION} | {camera["model"]} #{camera["num"]} | '
              f'{size[0]}x{size[1]} | ROI: {regions.active.source} {regions.active.xywh}')
        print(f'Settings: shutter {cap.metadata.get("ExposureTime", "unknown")} us, '
              f'analog gain {cap.metadata.get("AnalogueGain", "unknown")}, '
              f'color gains {cap.metadata.get("ColourGains", "unknown")}')
        if args.verbose:
            print('Config sources:', ', '.join(map(str, sources)) or 'defaults/CLI')
            print('Settings:', json.dumps(settings, default=str))
            print('Sensor mode:', json.dumps(rc._diagnostic_json(mode), default=str))
            print('Stream configuration:', json.dumps(cap.picam.camera_configuration(), default=str))
            print('JSON ROI:', regions.json.path if regions.json else 'none')
        if args.debug:
            print('Startup request metadata:', json.dumps(rc._diagnostic_json(cap.metadata), default=str))
        regions.capture_area(args.capture)
        if args.view=='roi' and regions.active.source=='fov':
            raise ValueError('ROI view requires an active ROI')
        configured = tree.get('capture', {})
        attribution = resolve_attribution(
            configured.get('artist') if args.artist is None else args.artist,
            configured.get('copyright') if args.copyright is None else args.copyright,
            legacy_copyright=(configured.get('legacy_copyright', False)
                              if args.legacy_copyright is None else args.legacy_copyright))
        session = Session(cap, regions, args, attribution=attribution)
        session.isp.update(isp_values)
        session.config_paths = [str(path) for path in sources]
        session.apply_af_region()
        if args.af_lock:
            cap.set_focus('af-lock')
        elif args.af_mode=='auto':
            cap.set_focus('single')
        elif args.af_mode=='manual' and not manual:
            position=cap.metadata.get('LensPosition')
            if position is None:
                raise ValueError('Manual focus requires a verified position or --lens-position')
            cap.set_focus('value',position)
        if args.once:
            start=perf_counter_ns()
            shot=session.take()
            shot.timing.update(display_ns=None,gui_event_ns=None,cycle_ns=perf_counter_ns()-start)
            image,timing=session.save()
            print('Saved', image)
            if args.verbose:
                print('Capture timing (ns):', json.dumps(timing))
        else:
            print('Preview controls: ? help, Space review, S save, Esc close.')
            (gui or run_gui)(session)
    finally:
        cap.release()


def main(argv=None):
    args = arguments(argv)
    try:
        run(args)
    except KeyboardInterrupt:
        return 130
    except (ValueError, RuntimeError, OSError, ImportError, EOFError) as exc:
        print(f'cam-imgcheck: {exc}', file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 1
    return 0


if __name__=='__main__':
    sys.dont_write_bytecode = True
    sys.exit(main())
