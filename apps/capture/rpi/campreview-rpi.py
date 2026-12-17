#!/usr/bin/env python3
"""CamPreview RPi: live ROI preview without image or session file output."""
from __future__ import annotations
import argparse
from copy import deepcopy
import json
import math
import os
import select
from pathlib import Path
import sys
import threading
import time
import traceback

if __name__ == '__main__':
    sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
HELPERS = HERE / 'rpi_preview' if (HERE / 'rpi_preview' / 'preview_deps.py').is_file() else HERE
if str(HELPERS) not in sys.path:
    sys.path.insert(0,str(HELPERS))
os.environ.setdefault('NO_AT_BRIDGE','1')
import cv2
from preview_deps import rc, common
from preview_backend import PreviewCapture, select_mode
from preview_geometry import ROI_MODES, ZOOMS, View, roi_source, map_roi, centered_bounds, rectangle, main_crop
from camera_shared.iso import iso_to_analogue_gain
from camera_shared.preview_panel import (
    CameraPreviewWindow, Information, desktop_geometry, image_state, layout_for, number, roi_shortcut,
)
from camera_shared.terminal_output import add_output_arguments, configure_pi_logging, resolve_output_level
VERSION = '1.1.3'
DISPLAY_LIMIT = (1100, 800)
VIEW_KEYS = (('P', 'Freeze'), ('R', 'Rotate'), ('Z', 'Zoom'), ('G', 'Gray'), ('I', 'Inverse'))
GENERAL_KEYS = (('T', 'Text'), ('F', 'Fullscreen'), ('Q / Esc', 'Quit'))


def positive(text):
    value = float(text)
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError('must be finite and positive')
    return value


def integer(text):
    value = int(text)
    if value < 0:
        raise argparse.ArgumentTypeError('must be nonnegative')
    return value


def lens(text):
    value = float(text)
    if not math.isfinite(value) or value < 0:
        raise argparse.ArgumentTypeError('LensPosition must be finite and nonnegative')
    return value


def parser():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--version',action='version',version='CamPreview RPi '+VERSION)
    add_output_arguments(p)
    p.add_argument('-i','--interactive',action='store_true',help='show camera chooser when several CSI cameras match')
    p.add_argument('--camera',type=integer,help='Picamera2 index (not model or list position)')
    p.add_argument('-n','--camera-number',type=int,help='1-based detected list entry')
    p.add_argument('--device',help='Picamera2 camera Id')
    p.add_argument('--list-cameras',action='store_true')
    p.add_argument('--list-capture-modes','--list-sensor-modes',action='store_true')
    p.add_argument('--list-resolutions',action='store_true')
    p.add_argument('--sensor-mode',type=integer)
    p.add_argument('--width',type=int)
    p.add_argument('--height',type=int)
    p.add_argument('--fps',type=positive)
    p.add_argument('--min-fps',type=positive,default=30.)
    p.add_argument('--strict-min-fps',action='store_true')
    p.add_argument('--roi',type=Path)
    p.add_argument('--fov',action='store_true',help='disable all ROI handling, even explicit ROI options')
    p.add_argument('-m','--mode',type=int,help='centered ROI mode 0..6; ignored when ROI JSON is active')
    p.add_argument('--roi-width',type=int)
    p.add_argument('--roi-height',type=int)
    p.add_argument('-e','--exposure',type=positive,help='manual exposure in ms')
    gain = p.add_mutually_exclusive_group()
    gain.add_argument('-g','--gain',type=positive,help='analogue multiplier')
    gain.add_argument('--iso',type=positive,help='Gain-based ISO scale: ISO 100 = analogue gain 1x.')
    p.add_argument('--auto-exposure',action=argparse.BooleanOptionalAction,default=None)
    p.add_argument('--auto-wb',action=argparse.BooleanOptionalAction,default=None)
    p.add_argument('--rgain',type=positive)
    p.add_argument('--bgain',type=positive)
    p.add_argument('--af-mode',choices=('auto','manual'))
    focus = p.add_mutually_exclusive_group()
    focus.add_argument('--af-lock',action='store_true')
    focus.add_argument('--focus-distance',type=rc._parse_focus_distance)
    focus.add_argument('--lens-position',type=lens)
    p.add_argument('-r','--rotate',type=int,choices=(0,90,180,270))
    p.add_argument('--config',type=Path)
    p.add_argument('--temperature-warn',type=positive,help='optional internal-sensor diagnostic threshold in C, not an ambient limit')
    return p


def parse_args(argv=None):
    p = parser()
    args = resolve_output_level(p.parse_args(argv))
    if args.iso is not None:
        try:
            args.gain = iso_to_analogue_gain(args.iso)
        except ValueError as exc:
            p.error(str(exc))
    def reject(condition,text):
        if condition:
            p.error(text)
    reject((args.width is None)!=(args.height is None),'--width and --height must be given together')
    reject(args.width is not None and min(args.width,args.height)<2,'preview dimensions must be >=2')
    reject(args.camera_number is not None and args.camera_number<1,'--camera-number starts at 1')
    reject((args.rgain is None)!=(args.bgain is None),'manual WB gains must be a pair')
    reject(args.rgain is not None and args.auto_wb is True,'manual WB conflicts with --auto-wb')
    reject(args.exposure is not None and args.auto_exposure is True,'--exposure conflicts with --auto-exposure')
    manual = args.af_lock or args.focus_distance is not None or args.lens_position is not None
    reject(manual and args.af_mode=='auto','manual focus conflicts with --af-mode auto')
    reject(args.af_mode=='manual' and not manual,'manual focus needs lock, distance or LensPosition')
    if manual:
        args.af_mode='manual'
    # ROI center options are validated after precedence, as in USB v0.11.
    return args


def configuration(args,camera):
    tree,sources = common.resolve_config_tree('rpi',explicit=args.config)
    settings = common.deep_merge(tree['defaults'],tree['cameras'].get(camera['key'],{}))
    exp = settings.setdefault('exposure',{'auto':True})
    wb = settings.setdefault('white_balance',{'auto':True})
    if args.auto_exposure is not None:
        exp['auto']=args.auto_exposure
    if args.exposure is not None:
        exp.update(auto=False,exposure_ms=args.exposure)
    if args.gain is not None:
        exp['analogue_gain']=args.gain
    if args.auto_wb is not None:
        wb['auto']=args.auto_wb
    if args.rgain is not None:
        wb.update(auto=False,rgain=args.rgain,bgain=args.bgain)
    if exp.get('auto') is False and 'exposure_ms' not in exp:
        raise ValueError('manual exposure requires --exposure or configured exposure_ms')
    if wb.get('auto') is False and (wb.get('rgain') is None or wb.get('bgain') is None):
        raise ValueError('manual WB requires both Rgain and Bgain')
    if args.width is None:
        resolution=settings.get('resolution')
        if resolution:
            args.width,args.height=resolution['width'],resolution['height']
    if args.fps is None:
        args.fps=settings.get('stream',{}).get('fps')
    if args.rotate is None:
        args.rotate=settings.get('transforms',{}).get('rotate',settings.get('geometry',{}).get('rotation',0))
    data,reference,centered,warnings=roi_source(args,settings,camera)
    active = not args.fov and (settings.get('use_roi',True) or args.roi is not None)
    if active and data is None:
        if args.mode is not None and not 0<=args.mode<len(ROI_MODES):
            raise ValueError('ROI mode must be 0..6')
        if (args.roi_width is None)!=(args.roi_height is None):
            raise ValueError('--roi-width and --roi-height must be paired')
        if centered and min(centered)<=0:
            raise ValueError('ROI dimensions must be positive')
    return settings,sources,data,reference,centered,warnings


def choose_camera(cameras,args):
    if args.interactive:
        filtered=[c for c in cameras if (args.camera is None or args.camera==c['num']) and (args.device is None or args.device==c.get('id'))]
        if not filtered:
            raise ValueError('no supported CSI camera matches the selection')
        if len(filtered)==1:
            return filtered[0]
        if not sys.stdin.isatty():
            raise ValueError('camera chooser requires a terminal')
        rc._print_cameras(filtered)
        choice=rc.cli_input.input_int('Camera list entry',default=1,min_value=1,max_value=len(filtered))
        return filtered[choice-1]
    return rc._select_camera(cameras,index=args.camera,device=args.device,camera_number=args.camera_number)


def menu_command(key, controls, af_supported, previous_focus, input_fn=input, *, requested=None, actual=None):
    """Terminal parsing only; no camera calls, suitable for a separate UI thread."""
    def ask(prompt, parse, default=None):
        while True:
            raw=input_fn(prompt).strip()
            if raw.lower() in ('cancel','q'):
                return None
            try:
                return parse(raw or default) if default is not None else parse(raw)
            except (ValueError,RuntimeError,TypeError,argparse.ArgumentTypeError) as exc:
                print('Invalid input:',exc)
    def choice(options):
        def parse(value):
            value=value.lower()
            if value not in options:
                raise ValueError('choose '+ '/'.join(options))
            return value
        return parse
    def number(name,scale=1):
        def parse(value):
            value = lens(value) if name=='LensPosition' else positive(value)
            rc._checked(value*scale,rc._bounds(controls,name),name)
            return value
        return parse
    if key=='a':
        if not af_supported:
            print('Camera has no AF controls')
            return None
        print('Focus: auto (continuous), lock (once), distance (approximate), raw/value (D), restore, cancel')
        method=ask('Focus [auto/lock/distance/raw/restore]: ',choice(('auto','lock','distance','raw','value','restore')))
        if method is None:
            return None
        if method=='restore' and previous_focus is None:
            print('No previously verified position; choose another focus mode.')
            return menu_command(key,controls,af_supported,previous_focus,input_fn)
        value=None
        if method=='distance':
            def distance(value):
                parsed=rc._parse_focus_distance(value)
                rc._checked(parsed['lens_position'],rc._bounds(controls,'LensPosition'),'LensPosition')
                return parsed
            value=ask('Approximate distance (mm/cm/m/inf): ',distance)
        elif method in ('raw','value'):
            value=ask('LensPosition (D): ',number('LensPosition'))
        if method in ('distance','raw','value') and value is None:
            return None
        return ('focus',(method,value))
    if key=='w':
        mode=ask('White balance [auto/manual/cancel]: ',choice(('auto','manual')))
        if mode is None:
            return None
        red=blue=None
        if mode=='manual':
            red=ask('Rgain: ',number('ColourGains'))
            if red is None:
                return None
            blue=ask('Bgain: ',number('ColourGains'))
            if blue is None:
                return None
        return ('wb',(mode=='auto',red,blue))
    exposure = key == 'e'
    name = 'ExposureTime' if exposure else 'AnalogueGain'
    scale = 1000 if exposure else 1
    unit = ' ms' if exposure else 'x'
    current = (requested or {}).get(name, {}).get('value')
    observed = (actual or {}).get(name)
    default = format(current / scale, 'g') if current is not None else 'auto'
    readback = f', actual {observed / scale:g}{unit}' if rc._finite(observed) else ''
    label = 'Exposure (ms; 0=auto)' if exposure else 'Analogue gain (multiplier or auto)'
    value = ask(f'{label} [{default}]{readback}, or cancel: ',
                lambda text: 'auto' if text.lower() == 'auto' or (exposure and text == '0')
                else number(name, scale)(text), default)
    if value is None:
        return None
    return ('exposure' if exposure else 'gain', (None if value == 'auto' else value,))


def preview_keys(distinct_roi, autofocus):
    focus = (('A', 'Focus'),) if autofocus else ()
    return (roi_shortcut(distinct_roi), *VIEW_KEYS, ('E', 'Exposure'), ('B', 'Analogue gain'),
            ('+ / -', 'Exposure step'),
            ('0', 'Auto exposure'), ('W', 'White balance'), *focus, *GENERAL_KEYS)


def field(label, value):
    return f'{label} {value}' if value else ''


def control_state(value):
    return value if value in ('SETTLING', 'VERIFIED', 'ERROR') else ''


def wb_values(values):
    if not isinstance(values, (tuple, list)) or len(values) != 2:
        return ''
    red, blue = (number(value, 3) for value in values)
    return f'R {red} / B {blue}' if red and blue else ''


def overlay(packet, view, camera, plan, roi_error=None, *, live=None):
    record, md = packet['record'], packet['metadata']
    status, af = record['status'], record['af']
    exposure, wb = record['exposure'], record['white_balance']
    title = f'{"FROZEN" if view.frozen else "LIVE"} | {camera["model"].upper()} #{camera["num"]} | {image_state(view.grayscale, view.inverse)}'
    width, height = plan['size']
    configured = number(plan.get('fps'), 1)
    requested = number(plan.get('requested_fps'), 1)
    groups = [
        (f'{width} x {height}', f'Sensor mode {plan["index"]}',
         'ROI' if view.roi_view and not roi_error else 'FOV', f'Zoom {ZOOMS[view.zoom_index]}x', f'Rotation {view.rotate} deg'),
        (field('FPS measured', number(record.get('measured_fps'), 1)), field('Configured FPS', configured),
         field('Requested FPS', requested if requested != configured else ''),
         field('Frame', number(md.get('FrameDuration'), 3, ' ms', factor=.001))),
        (field('Exposure readback', number(md.get('ExposureTime'), 3, ' ms', factor=.001)),
         field('Requested', number(exposure.get('requested_us'), 3, ' ms', factor=.001)),
         'Auto exposure' if exposure['mode'] == 'auto' else control_state(status.get('ExposureTime'))),
        (field('Analogue gain', number(md.get('AnalogueGain'), 2)),
         field('Requested', number(exposure.get('requested_analogue_gain'), 2)),
         'Auto gain' if exposure['mode'] != 'auto' and status.get('AnalogueGain') == 'AUTO'
         else control_state(status.get('AnalogueGain')),
         field('Digital gain', number(md.get('DigitalGain'), 3))),
        (f'WB {wb["mode"]}', wb_values(md.get('ColourGains')),
         field('Requested', wb_values(wb.get('requested_colour_gains'))), control_state(status.get('ColourGains')),
         field('AWB state', str(md['AwbState']) if md.get('AwbState') is not None else '')),
        (field('Sensor temperature', number(md.get('SensorTemperature'), 1, ' C')),),
    ]
    if af['supported']:
        distance = af.get('actual_nominal_distance')
        groups.append((field('AF', af.get('method')), field('Lens', number(md.get('LensPosition'), 2, ' D')),
                       field('Nominal distance', rc._distance_label(distance) if distance is not None else ''),
                       field('Requested lens', number(af.get('requested_lens_position'), 2, ' D')),
                       control_state(status.get('LensPosition')),
                       field('AF state', str(md['AfState']) if md.get('AfState') is not None else '')))
    notices = []
    if record.get('focus_error'):
        notices.append('Focus error: ' + record['focus_error'])
    if roi_error:
        notices.append('ROI error: ' + roi_error)
    if live is not None:
        current = live['metadata']
        live_record = live['record']
        labels = (('ExposureTime', 'Exposure'), ('AnalogueGain', 'Gain'), ('ColourGains', 'WB'), ('LensPosition', 'Focus'))
        verification = tuple(f'{label} {state.lower()}' for key, label in labels
                             if (state := control_state(live_record['status'].get(key))))
        distance = live_record['af'].get('actual_nominal_distance')
        groups.append(('LIVE controls', field('Exposure', number(current.get('ExposureTime'), 3, ' ms', factor=.001)),
                       field('Gain', number(current.get('AnalogueGain'), 2)), wb_values(current.get('ColourGains')),
                       field('Lens', number(current.get('LensPosition'), 2, ' D')),
                       field('Nominal distance', rc._distance_label(distance) if distance is not None else ''),
                       *verification))
    return Information(title, tuple(groups), tuple(notices))


def run(args,*,factory=None,cameras=None,window_factory=CameraPreviewWindow):
    configure_pi_logging(args.debug)
    run_started=time.monotonic()
    cameras=rc.camera_rpi.discover_cameras(index=args.camera, device=args.device) if cameras is None else cameras
    if args.list_cameras:
        rc._print_cameras(cameras)
        return 0
    camera=choose_camera(cameras,args)
    cap=window=None
    menu_thread=None
    closing=threading.Event()
    try:
        cap=PreviewCapture(camera,factory=factory)
        modes=cap.modes
        if args.list_capture_modes or args.list_resolutions:
            for i,mode in enumerate(modes):
                print(f'{i}: {mode.get("size")} {mode.get("bit_depth")} bit; advertised max {mode.get("fps")} fps; sensor crop {mode.get("crop_limits")}')
            return 0
        settings,sources,data,reference,centered,warnings=configuration(args,camera)
        plan=select_mode(modes,size=(args.width,args.height) if args.width is not None else None,
            fps=args.fps,min_fps=args.min_fps,strict=args.strict_min_fps,index=args.sensor_mode,centered=centered,
            maximum=data is None and args.mode==6 and not args.fov and settings.get('use_roi',True))
        crops=[rectangle(m['crop_limits']) for m in modes if m.get('crop_limits') is not None]
        full_crop=max(crops,key=lambda r:r[2]*r[3]) if crops else None
        cap.target_fps,cap.min_fps,cap.strict=plan['fps'],args.min_fps,args.strict_min_fps
        cap.temperature_warn=args.temperature_warn
        cap.configure(plan['mode'],plan['size'],settings,
            af_mode='auto' if args.af_lock else args.af_mode,lens_position=args.lens_position,focus_distance=args.focus_distance)
        plan['fps']=cap.target_fps
        plan['requested_fps'] = args.fps
        print(f'CamPreview RPi {VERSION}: {camera["model"]}, index={camera["num"]}, Id={camera.get("id")}')
        print(f"Preview: {plan['size'][0]}x{plan['size'][1]} @ {plan['fps']:g} fps target")
        print('Controls: Space ROI/FOV, P pause, Z zoom, T text, F fullscreen, Q/Esc close.')
        if args.verbose:
            print('Config sources:', ', '.join(map(str, sources)) or 'defaults/CLI')
            print('Resolved settings:', json.dumps(settings, default=str))
            print('Sensor mode:', plan['index'], plan['mode'])
            print('Camera configuration:', json.dumps(cap.picam.camera_configuration(), default=str))
        for message in warnings+plan['warnings']:
            print('WARNING:',message)
        transform=settings.get('transforms',{})
        view=View(args.rotate,transform.get('grayscale',False),transform.get('inverse',False))
        view.text=True
        view.roi_view=data is not None or centered is not None
        desktop = desktop_geometry()
        initial = centered or plan['size']
        if view.rotate in (90, 270):
            initial = initial[::-1]
        layout = layout_for(initial, desktop, DISPLAY_LIMIT, preview_keys(view.roi_view, cap.af_supported))
        window = window_factory('CamPreview RPi', desktop=desktop, initial=layout)
        page = 0
        pointer=[None]
        def mouse(event,x,y,flags,userdata):
            if event==cv2.EVENT_MOUSEMOVE:
                pointer[0]=(x,y)
        cv2.setMouseCallback(window.name,mouse)
        started=time.monotonic()
        cap.start()
        if args.af_lock:
            cap.submit('focus','lock',None)
        last=None
        last_error=None
        previous_status=None
        last_display=0.
        last_render_key=None
        bounds = None
        draw_count=0
        measured_display=None
        display_start=None
        min_fps_warned=False
        def open_menu(key):
            def terminal_input(prompt):
                print(prompt,end='',flush=True)
                while not closing.is_set():
                    ready,_,_=select.select([sys.stdin],[],[],.1)
                    if ready:
                        line=sys.stdin.readline()
                        if not line:
                            raise EOFError
                        return line.rstrip('\n')
                raise EOFError
            def terminal():
                try:
                    print('Enter settings in the terminal; live preview continues. Then return focus to the preview window.')
                    while not closing.is_set():
                        command = menu_command(key, cap.controls, cap.af_supported, cap.last_confirmed_focus,
                                               terminal_input, requested=cap.requested_controls(), actual=cap.metadata)
                        if command is None or closing.is_set():
                            break
                        name,values=command
                        try:
                            cap.submit(name,*values).result(timeout=2.)
                            print('Setting requested; follow SETTLING/VERIFIED in preview. Return focus to preview window.')
                            break
                        except Exception as exc:
                            print('Setting failed:',exc,'Retry or cancel.')
                except (EOFError,KeyboardInterrupt):
                    print('Menu cancelled')
                except (OSError,ValueError) as exc:
                    print('Terminal menu unavailable:',exc)
            thread=threading.Thread(target=terminal,name='rpi-preview-terminal',daemon=True)
            thread.start()
            return thread
        while True:
            if cap.error:
                raise RuntimeError(cap.error)
            packet=cap.output.get()
            if packet is not None:
                last=packet
                if display_start is None:
                    display_start=time.monotonic()
                    if args.verbose:
                        print(f'First frame: {display_start-started:.3f} s after stream start; total startup {display_start-run_started:.3f} s. Verification does not gate preview.')
                statuses=packet['record']['status']
                signature=(tuple(statuses.items()),packet['record'].get('focus_error'))
                if signature!=previous_status:
                    print('Readback:',statuses)
                    if packet['record'].get('focus_error'):
                        print('AF ERROR:',packet['record']['focus_error'])
                    if args.debug or any(s=='ERROR' for s in statuses.values()):
                        print('Diagnostics:',json.dumps(packet['record']['verification'],default=str))
                    previous_status=signature
                fps=packet['record'].get('measured_fps')
                if fps is not None and time.monotonic()-started>2 and fps<args.min_fps*.95 and not min_fps_warned:
                    message=f'measured delivery {fps:.2f} fps below minimum {args.min_fps:g} (exposure/AF/system load can limit it)'
                    if args.strict_min_fps:
                        raise RuntimeError(message)
                    print('WARNING:',message)
                    min_fps_warned=True
            while cap.events:
                print(cap.events.popleft())
            if last is None:
                if time.monotonic()-started>max(5.,cap.timeout):
                    raise RuntimeError('no valid preview frame before startup timeout')
            else:
                if time.monotonic()-last['received']>max(5.,cap.timeout):
                    raise RuntimeError('preview stream stalled')
                display=view.frozen or last
                roi_error=None
                try:
                    bounds=map_roi(data,plan['size'],main_crop(display['metadata']),reference,full_crop) if data is not None else centered_bounds(plan['size'],centered)
                except ValueError as exc:
                    bounds=centered_bounds(plan['size'],None)
                    roi_error=str(exc)
                    if roi_error!=last_error:
                        print('ROI ERROR:',roi_error)
                        last_error=roi_error
                shown_size=(bounds[2],bounds[3]) if view.roi_view else plan['size']
                if view.rotate in (90,270):
                    shown_size=shown_size[::-1]
                fullscreen = getattr(window, 'fullscreen', False)
                render_key = (display['sequence'], view.rotate, view.grayscale, view.inverse, view.roi_view,
                              view.zoom_index, view.text, bool(view.frozen), fullscreen, roi_error, page)
                if render_key != last_render_key or (view.frozen and view.text and time.monotonic() - last_display > .5):
                    distinct = bounds != (0, 0, *plan['size'])
                    keys = preview_keys(distinct, cap.af_supported) if view.text else ()
                    layout = layout_for(shown_size, desktop, DISPLAY_LIMIT, keys, fullscreen=fullscreen, page=page)
                    image = view.render(display, bounds, layout.image, settings.get('geometry'))
                    info = overlay(display, view, camera, plan, roi_error, live=last if view.frozen else None) if view.text else None
                    if roi_error and info is None:
                        info = Information('ROI error', (), (roi_error,))
                    window.show(image, info, layout=layout)
                    draw_count+=1
                    measured_display=(draw_count-1)/max(.001,time.monotonic()-display_start) if draw_count>1 else None
                    last_render_key=render_key
                    last_display=time.monotonic()
            key=cv2.waitKey(1)&0xff
            if window.is_closed() or key in (27,ord('q'),ord('Q')):
                break
            if key != 255 and chr(key).lower() in ('a', 'w', 'e', 'b'):
                letter=chr(key).lower()
                if letter=='a' and not cap.af_supported:
                    print('Camera has no AF controls')
                elif not sys.stdin.isatty():
                    print('A/W/E/B menus require an interactive terminal')
                elif menu_thread is None or not menu_thread.is_alive():
                    menu_thread=open_menu(letter)
                else:
                    print('Finish or cancel the active terminal menu first')
            elif key in (ord('+'),ord('='),ord('-'),ord('_')):
                cap.submit('step',1 if key in (ord('+'),ord('=')) else -1)
            elif key==ord('0'):
                cap.submit('exposure', None)
            elif key in (ord('r'),ord('R')):
                view.rotate=(view.rotate+90)%360
            elif key in (ord('g'),ord('G')):
                view.grayscale=not view.grayscale
            elif key in (ord('i'),ord('I')):
                view.inverse=not view.inverse
            elif key==32 and last is not None and bounds != (0,0,*plan['size']):
                view.roi_view=not view.roi_view
            elif key in (ord('p'),ord('P')) and last is not None:
                view.toggle_freeze(last)
            elif key in (ord('z'),ord('Z')):
                view.zoom(layout.image_point(pointer[0]), layout.image)
            elif key in (ord('t'),ord('T')):
                view.text=not view.text
                page = 0
            elif key == 9 and layout.pages > 1:
                page += 1
            elif key in (ord('f'),ord('F')):
                window.toggle_fullscreen()
                cv2.setMouseCallback(window.name,mouse)
        if args.verbose and measured_display is not None:
            print(f'Measured GUI render average {measured_display:.2f} fps; callback delivery {cap.measured_fps}; neither is advertised sensor FPS')
        return 0
    finally:
        closing.set()
        if menu_thread is not None:
            menu_thread.join(timeout=2.5)
        try:
            if cap:
                cap.release()
        finally:
            if window:
                window.close()


def main(argv=None):
    args=parse_args(argv)
    try:
        return run(args)
    except (KeyboardInterrupt,EOFError):
        print('Stopped')
        return 130
    except Exception as exc:
        print('ERROR:',exc,file=sys.stderr)
        if args.debug:
            traceback.print_exc()
        return 1


if __name__=='__main__':
    raise SystemExit(main())
