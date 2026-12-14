"""HighGUI still review. Mouse coordinates map to the rendered image only."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
import math
import json
from time import perf_counter_ns

import cv2
import numpy as np
from camera_shared.camera_preview import (
    SHORTCUT_MARGIN, SHORTCUT_ROW_HEIGHT, crop_image, draw_shortcut_row,
    rotate_image, screen_size, shortcut_rows,
)
from . import ISP_NAMES, VERSION
from .regions import stream_rect
from .review import analyze_patch, set_isp
from .sharpness_history import SharpnessHistory, draw_history

TITLE = f'cam-imgcheck {VERSION}'
KEY_GUIDE = (
    ('Capture and review', (
        ('P', 'Pause / resume'), ('S', 'Save'), ('Space / Enter', 'Capture or approve'),
        ('L', 'Live / cancel reference'), ('X', 'FAST / VERIFIED'), ('Q / Esc', 'Quit'),
    )),
    ('View and analysis', (
        ('R', 'Rotate CW'), ('U', 'ROI source'), ('V', 'ROI view'), ('O', 'Reset'), ('B', 'Full field'),
        ('Mouse drag', 'Manual ROI'), ('T', 'Analysis'), ('H', 'Histogram'), ('J', 'Channels'),
        ('D', 'Histogram background'), ('Y', 'Histogram corner'), ('7 / 8', 'Histogram opacity'),
        ('Z', 'Sharpness history'), ('N', 'Sharpness area'), ('6', 'Sharpness corner'),
        ('4 / 5', 'Sharpness opacity'), ('Backspace', 'Reset sharpness history'),
    )),
    ('Camera controls', (
        ('+ / -', 'Exposure'), ('E', 'Exact shutter'), ('1 / 2', 'Gain'), ('G', 'Exact gain'),
        ('0', 'Auto exposure'), ('K', 'Lock exposure, gain and WB'), ('W', 'White balance'),
        ('F / C / M', 'AF single / continuous / lock'), ('[ / ]', 'Lens'),
        ('I', 'Select ISP control'), (', / .', 'Adjust ISP'),
    )),
)


@dataclass(frozen=True)
class ViewMap:
    xywh: tuple
    width: int
    height: int
    rotation: int = 0

    def native_cell(self, x, y):
        """Indices and dimensions in the *unrotated resized* image."""
        if not (0 <= x < self.width and 0 <= y < self.height):
            return None
        w,h=self.width,self.height
        if self.rotation==90:
            return y,w-1-x,h,w
        if self.rotation==180:
            return w-1-x,h-1-y,w,h
        if self.rotation==270:
            return h-1-y,x,h,w
        return x,y,w,h

    def point(self, x, y):
        cell=self.native_cell(x,y)
        if cell is None:
            return None
        u,v,dw,dh=cell
        left,top,w,h=self.xywh
        return left+u*w//dw,top+v*h//dh

    def drag(self, first, last):
        a,b=self.native_cell(*first),self.native_cell(*last)
        if a is None or b is None:
            return None
        def interval(i,j,n,display_size):
            lo,hi=sorted((i,j))
            # An INTER_AREA display pixel can cover multiple source pixels.
            end=((hi+1)*n+display_size-1)//display_size if n>display_size else hi*n//display_size+1
            return lo*n//display_size,end
        left,top,w,h=self.xywh
        x0,x1=interval(a[0],b[0],w,a[2])
        y0,y1=interval(a[1],b[1],h,a[3])
        return left+x0,top+y0,x1-x0,y1-y0


HIST_MODES = ('RGB','GRAY','RGB+GRAY')
CAMERA_KEYS = ('+','=','-','0','f','c','m','[',']','1','2','exp','ag','wb','wb-lock','w','k',',','.')
CORNERS = ('bottom-right','bottom-left','top-left','top-right')


def histogram(display, metrics, mode, background, opacity, position):
    """Paint a labeled inset on the resized display copy, never the camera frame."""
    keys = {'RGB':'RGB','GRAY':('BW',),'RGB+GRAY':('R','G','B','BW')}[mode]
    colors = {'R':(30,30,255),'G':(30,240,30),'B':(255,120,30),'BW':(230,230,230)}
    h,w = display.shape[:2]
    width,height = min(max(16,round(w*.48)),300,w),min(max(12,round(h*.3)),100,h)
    if width<16 or height<12:
        return
    left=w-width if position.endswith('right') else 0
    top=h-height if position.startswith('bottom') else 0
    inset=display[top:top+height,left:left+width]
    alpha=1.0 if background=='opaque' else opacity/100
    dark=np.full_like(inset,(24,19,14))
    cv2.addWeighted(inset,1-alpha,dark,alpha,0,dst=inset)
    ink=np.zeros_like(inset)
    maximum=max(max(metrics['histogram'][k]) for k in keys) or 1
    for k in keys:
        values=np.asarray(metrics['histogram'][k])
        pts=np.column_stack((np.linspace(0,width-1,256),
                             height-1-(height-12)*values/maximum)).astype(np.int32)
        cv2.polylines(ink,[pts],False,colors[k],1,cv2.LINE_8)
    cv2.putText(ink,mode,(2,11),cv2.FONT_HERSHEY_SIMPLEX,.35,(255,255,255),1,cv2.LINE_8)
    painted=np.any(ink!=0,axis=2)
    inset[painted]=ink[painted]
    return height


def render(shot, region, roi_view, hist, metrics, status, args, *, mode='REVIEW', fps=None, selected_isp=None,
           viewport=(1120, 660), page=0, requested=None, sharpness=None):
    view = region if roi_view else None
    xywh = view.xywh if view else (0,0,*region.size)
    w,h = xywh[2:]
    portrait_turn = args.rotate in (90,270)
    record=shot.camera_record
    md=record['frame_metadata']
    exp=record['exposure'] if requested is None else requested
    def number(value, missing='--'):
        if value is None:
            return missing
        return str(value) if isinstance(value,(int,np.integer)) else f'{value:.6g}'

    camera=record['camera']
    exposure=number(exp['requested_us'],'auto')+' / '+number(md.get('ExposureTime'))
    gain=number(exp['requested_analogue_gain'],'auto')+' / '+number(md.get('AnalogueGain'))
    comparison=record.get('wysiwyg',{})
    if comparison.get('result')=='deviation':
        status=(status+'   WYSIWYG deviation').strip()
    if not status and record.get('controls_pending'):
        status = 'Waiting for camera readback'
    controls = f'EXP {exposure} us  |  AG {gain}  (requested / camera)'
    if mode == 'PAUSED':
        source = 'preview' if record.get('pixel_source') == 'lores' else 'main'
        pw, ph = stream_rect(xywh, region.size, shot.image.shape)[2:]
        status = f'{source} {pw}x{ph} px' + (f' | {status}' if status else '')
    elif mode == 'REFERENCE':
        status = status or 'Verified main reference ready for approval'
    base, keys = status_rows(mode, camera, args.preview_mode, fps, controls, status, args.show_keys)
    details = []
    if not args.show_keys and args.analysis=='show' and metrics is not None:
        wb=record['white_balance']
        focus=record['af']
        target = (f'{shot.saved_area.source} {shot.saved_area.xywh}'
                  if mode == 'REVIEW' and record['frame_role'] == 'still' else 'current view' if mode == 'PAUSED' else 'new still')
        sensor=record.get('sensor_mode',{})
        lines = [
            f'Analysis  {region.source} {region.xywh}   View  {"ROI" if roi_view else "FOV"}   Save  {target}',
            f'Main  {region.size}   Sensor  {sensor.get("size")} {sensor.get("bit_depth")} bit   Rotation {args.rotate} deg',
            f'Y mean  FOV {shot.metrics["fov_bw_mean"]:.2f}   area {metrics["bw_mean"]:.2f}   Sharpness  {number(metrics["sharpness"])}   Clipped  {metrics["clipped_percent"]:.2f}%',
            f'AF  {focus.get("method")}   Lens D (req / actual)  {number(focus.get("requested_lens_position"))} / {number(md.get("LensPosition"))}   state {md.get("AfState")}   window {record["af_window"]["status"]}',
            f'WB  {wb["mode"]}   R/B (req / actual)  {wb.get("requested_colour_gains")} / {md.get("ColourGains")}',
            f'Digital gain  {number(md.get("DigitalGain"))}   f/ (operator) {args.aperture}   ISP  {selected_isp or "--"}  {record["isp_requested"].get(selected_isp)} / {md.get(selected_isp)}',
        ]
        for k,v in metrics['channel_levels'].items():
            lines.append(f'{k:4}  mean {v["mean"]:6.2f}   median {v["median"]:6.1f}   low {v["low_percent"]:.2f}%   high {v["high_percent"]:.2f}%   clip {v["clipped_percent"]:.2f}%')
        difference=comparison.get('absolute_differences',{})
        lines.append('WYSIWYG  '+comparison.get('result','--')+
                     '   mean Y delta '+number(difference.get('mean_y_dn'))+
                     ' DN   RGB max delta '+number(difference.get('max_mean_rgb_dn'))+' DN')
        if 'sensor_delta_ns' in comparison:
            gap = comparison['sensor_delta_ns']
            lines.append('Reference to still (sensor): ' +
                         ('unavailable' if gap is None else f'{gap / 1e6:.3f} ms'))
        if comparison.get('failed'):
            lines.append('Outside limits  '+', '.join(comparison['failed']))
        details = [('Measurements', 'section'), *((line, 'text') for line in lines)]

    oriented_w,oriented_h = (h,w) if portrait_turn else (w,h)
    panel_w = min(viewport[0], max(min(viewport[0], 780), args.display_width))
    panels = footer_panels(base, keys, details, panel_w, viewport[1], page, args.show_keys)
    max_height = max(1, min(args.display_height, viewport[1] - footer_height(panels)))
    scale = min(args.display_width/oriented_w, panel_w/oriented_w, max_height/oriented_h)
    width,height = max(1,round(oriented_w*scale)), max(1,round(oriented_h*scale))
    mapping = ViewMap(xywh,width,height,args.rotate)
    scaled_w,scaled_h = (height,width) if portrait_turn else (width,height)
    patch = crop_image(shot.image, stream_rect(xywh, region.size, shot.image.shape))
    interpolation = cv2.INTER_AREA if scaled_w < patch.shape[1] or scaled_h < patch.shape[0] else cv2.INTER_NEAREST
    display = cv2.resize(patch, (scaled_w,scaled_h), interpolation=interpolation)
    if region.source != 'fov':
        x,y,rw,rh = region.xywh
        if roi_view:
            first,last=(0,0),(scaled_w-1,scaled_h-1)
        else:
            first=(x*scaled_w//w,y*scaled_h//h)
            last=(((x+rw)*scaled_w+w-1)//w-1,((y+rh)*scaled_h+h-1)//h-1)
        cv2.rectangle(display,first,last,(255,255,0) if region.source=='json' else (0,255,0),1)
    display=rotate_image(display,args.rotate)
    hist_mode = 'RGB+GRAY' if hist is True else hist
    hist_height = 0
    if metrics is not None and hist_mode and hist_mode!='off':
        hist_height = histogram(display,metrics,hist_mode,args.hist_background,args.hist_opacity,args.hist_position)
    if sharpness is not None:
        inset_offset = hist_height if args.sharpness_position == args.hist_position else 0
        draw_history(display, sharpness, active_roi=region.source != 'fov',
                     corner=args.sharpness_position, opacity=args.sharpness_opacity,
                     inset_offset=inset_offset or 0)
    return with_footer(display, panels, panel_w), mapping


FONT = cv2.FONT_HERSHEY_SIMPLEX
PANEL_BG = (27, 24, 21)
SECTION_BG = (43, 36, 31)
MARGIN = SHORTCUT_MARGIN
FONTS = {'title': (.66, 26, (221, 238, 139)), 'section': (.59, 27, (214, 224, 135)),
         'text': (.48, 20, (234, 237, 239)), 'notice': (.49, 21, (111, 201, 255))}
COMMAND_STYLES = ('keys', 'command')


def status_rows(mode, camera, preview_mode, fps, controls, status, help_visible=False):
    if mode == 'LIVE':
        label = f'LIVE {preview_mode.upper()}'
        description = 'Lores for aiming and tuning' if preview_mode == 'fast' else 'Main pixels with settled control readback'
        cadence = f'   {fps:.1f} fps' if fps is not None else ''
        switch = 'VERIFIED' if preview_mode == 'fast' else 'FAST'
        keys = (('P', 'Pause'), ('S', 'Capture & save'), ('X', switch))
    else:
        label = 'STILL REVIEW' if mode == 'REVIEW' else mode
        description = 'Review the displayed image'
        cadence = ''
        keys = {'PAUSED': (('P', 'Resume'), ('S', 'Save frozen view')),
                'REFERENCE': (('Enter', 'Capture'), ('S', 'Capture & save'), ('L', 'Cancel')),
                'REVIEW': (('S', 'Save reviewed still'), ('L', 'Live'))}[mode]
    return ([(f'{label}   |   {camera["model"]} #{camera["num"]}{cadence}', 'title'),
            (controls, 'text'),
            (status or description, 'notice' if status else 'text')],
            (('?', 'Hide help' if help_visible else 'Help'), *keys))


@dataclass(frozen=True)
class TextRun:
    x: int
    text: str


def text_width(text, style):
    return cv2.getTextSize(text, FONT, FONTS[style][0], 1)[0][0]


def text_lines(line, style, available):
    text = ''
    for word in line.split():
        trial = f'{text} {word}'.strip()
        if text and text_width(trial, style) > available:
            yield text
            text = word
        else:
            text = trial
        while text_width(text, style) > available and len(text) > 1:
            split = len(text)-1
            while split > 1 and text_width(text[:split], style) > available:
                split -= 1
            yield text[:split]
            text = text[split:]
    if text:
        yield text


def text_rows(lines, width):
    return tuple((style, (TextRun(MARGIN, text),)) for line,style in lines
                 for text in text_lines(line, style, width-2*MARGIN))


@lru_cache(maxsize=32)
def command_rows(commands, width, style='keys'):
    return tuple((style, runs) for runs in shortcut_rows(commands, width))


@lru_cache(maxsize=12)
def help_rows(width):
    rows = []
    for title, commands in KEY_GUIDE:
        rows.extend(text_rows([(title, 'section')], width))
        rows.extend(command_rows(commands, width, 'command'))
    return tuple(rows)


def row_height(style):
    return SHORTCUT_ROW_HEIGHT if style in COMMAND_STYLES else FONTS[style][1]


def rows_height(rows):
    return sum(row_height(style) for style, _ in rows)


def draw_panel(width, rows):
    panel = np.full((rows_height(rows),width,3),PANEL_BG,dtype=np.uint8)
    y = 0
    for style, runs in rows:
        spacing = row_height(style)
        if style in COMMAND_STYLES:
            row = panel[y:y+spacing]
            if style == 'keys':
                row[:] = SECTION_BG
            draw_shortcut_row(row, runs)
        else:
            scale, _, color = FONTS[style]
            if style in ('title','section'):
                panel[y:y+spacing] = SECTION_BG
            for run in runs:
                cv2.putText(panel,run.text,(run.x,y+spacing-6),FONT,scale,color,1,cv2.LINE_AA)
        y += spacing
    return panel


@lru_cache(maxsize=24)
def static_panel(width, rows):
    panel = draw_panel(width, rows)
    panel.setflags(write=False)
    return panel


def footer_panels(base, keys, details, width, height, page, show_help):
    rows = text_rows(base, width)
    compact = command_rows(keys, width)
    extra = help_rows(width) if show_help else text_rows(details, width)
    budget = height - min(160, height//3) - 8 - rows_height(rows) - rows_height(compact)
    if extra and rows_height(extra) > budget:
        page_size = max(1, (budget - SHORTCUT_ROW_HEIGHT) // max(row_height(style) for style, _ in extra))
        pages = math.ceil(len(extra) / page_size)
        page %= pages
        extra = (extra[page*page_size:(page+1)*page_size]
                 + command_rows((('Tab', f'Next page ({page+1}/{pages})'),), width))
    panels = (draw_panel(width, rows), static_panel(width, compact))
    if extra:
        panels += (static_panel(width, extra) if show_help else draw_panel(width, extra),)
    return panels


def footer_height(panels):
    return 8 + sum(panel.shape[0] for panel in panels)


def with_footer(display, panels, panel_w):
    height,width=display.shape[:2]
    canvas=np.zeros((height+footer_height(panels),panel_w,3),np.uint8)
    canvas[height:] = PANEL_BG
    canvas[:height,:width]=display
    y = height+4
    for panel in panels:
        end = y+panel.shape[0]
        canvas[y:end] = panel
        y = end
    return canvas


def control(cap, key, *, verify_exposure=True):
    if key in ('+','=','-'):
        cap.step_exposure(-1 if key=='-' else 1)
    elif key=='0':
        cap.set_exposure(None)
        if verify_exposure:
            cap.read(record_preview=False)
    else:
        if not cap.af_supported:
            raise ValueError('Mechanical focus: camera has no AF controls')
        if key=='f':
            cap.set_focus('single')
        elif key=='m':
            cap.set_focus('af-lock')
        elif key=='c':
            cap.set_focus('auto')  # the existing verifier calls Continuous "auto"
        else:
            value = cap.metadata.get('LensPosition')
            if value is None:
                raise ValueError('No LensPosition readback')
            low,high=cap.controls['LensPosition'][:2]
            target=min(high,max(low,value+(.1 if key==']' else -.1)))
            cap.set_focus('value',target)
    return cap.status_text()


def tune(session, key, shown, isp, value=None, *, fast=False):
    cap=session.cap
    md=shown.camera_record['frame_metadata']
    if key in ('+','=','-'):
        direction=-1 if key=='-' else 1
        observed=cap.manual_us or md['ExposureTime']
        requested=round(observed*2**(direction*session.args.ev_step))
        lo,hi=cap.exposure_limits
        if not lo<=requested<=hi:
            raise ValueError(f'Exposure step requests {requested} us outside mode limits {lo}..{hi}')
        cap.step_exposure(direction,ev=session.args.ev_step,observed_us=observed,verify=False)
    elif key=='exp':
        cap.set_exposure(value/1000)
    elif key in ('1','2','ag','k'):
        gain=float(cap.expected_gain if key in ('1','2') and cap.expected_gain is not None else md['AnalogueGain'])
        if key in ('1','2'):
            lo,hi=cap.gain_limits
            gain=min(hi,max(lo,gain*2**((1 if key=='2' else -1)*session.args.ev_step)))
        elif key=='ag':
            gain=value
        old=cap.fixed_gain
        cap.fixed_gain=gain
        try:
            cap.set_exposure(md['ExposureTime']/1000)
        except Exception:
            cap.fixed_gain=old
            raise
        if key=='k':
            cap.set_white_balance(False,*md['ColourGains'],verify=False)
    elif key in ('wb-lock','wb'):
        cap.set_white_balance(False,*(md['ColourGains'] if key=='wb-lock' else value),verify=False)
    elif key=='w':
        cap.set_white_balance(True,verify=False)
    elif key in (',','.'):
        if isp is None:
            raise ValueError('No supported numeric ISP control')
        lo,hi,default=cap.controls[isp][:3]
        current=session.isp.get(isp,shown.camera_record['frame_metadata'].get(isp,default))
        if current is None:
            raise ValueError('No starting value for '+isp)
        value=max(float(lo),min(float(hi),float(current)+(.1 if key=='.' else -.1)))
        if isinstance(lo,int) and isinstance(hi,int):
            value=max(lo,min(hi,round(current)+(1 if key=='.' else -1)))
        session.isp[isp]=set_isp(cap,isp,value)
    else:
        control(cap,key,verify_exposure=False)
    return session.fast_preview() if fast else session.preview()


def requested_update(key, shot, args, value):
    """Provisional values for the footer before the camera worker can reply."""
    exp = dict(shot.camera_record['exposure'])
    md = shot.camera_record['frame_metadata']
    if key in ('+', '=', '-'):
        start = exp['requested_us'] or md.get('ExposureTime')
        if start is not None:
            exp['requested_us'] = round(start * 2**((-1 if key == '-' else 1)*args.ev_step))
    elif key == 'exp':
        exp['requested_us'] = value
    elif key == '0':
        exp['requested_us'] = None
    elif key in ('1', '2'):
        start = exp['requested_analogue_gain'] or md.get('AnalogueGain')
        if start is not None:
            exp['requested_analogue_gain'] = start * 2**((-1 if key == '1' else 1)*args.ev_step)
    elif key == 'ag':
        exp['requested_analogue_gain'] = value
    return exp


def run_gui(session):
    args,regions=session.args,session.regions
    mode='REVIEW' if args.no_live else 'LIVE'
    hist=args.hist_mode or 'RGB+GRAY'
    channels='RGB+GRAY' if hist=='off' else hist
    if args.hide_histogram:
        hist='off'
    roi_view=args.view=='roi'
    sharpness_scope=args.sharpness_scope
    sharpness=SharpnessHistory(args.sharpness_seconds, sharpness_scope) if args.sharpness_history else None
    shown=mapping=anchor=mouse_rect=None
    pending=None
    reference_action=None
    queued=deque()
    action=None
    status='Waiting for camera frame'
    dirty=True
    error_notice=''
    requested=None
    display_times=deque(maxlen=32)
    fps=None
    page=0
    editor=None
    edit_text=''
    edit_reference=None
    skipped=0
    stopping=False
    seen_visible=False
    saved_until=0
    selected=[k for k in ISP_NAMES if k in session.cap.controls]
    isp=args.isp_select or (selected[0] if selected else None)
    screen_w,screen_h = screen_size()
    viewport = max(320, screen_w-24), max(300, screen_h-65)

    def mouse(event,x,y,flags,param):
        nonlocal anchor,mouse_rect
        if mapping is None or editor:
            anchor=None
            return
        if event==cv2.EVENT_LBUTTONDOWN:
            anchor=(mapping,(x,y))
        elif event==cv2.EVENT_LBUTTONUP and anchor:
            original,first=anchor
            anchor=None
            if original==mapping:
                mouse_rect=mapping.drag(first,(x,y))

    def submit(kind,fn,*params,**kwargs):
        nonlocal pending,action,started
        session.presentation.update(rotate=args.rotate,analysis=args.analysis,view='roi' if roi_view else 'fov',hist_visible=hist!='off',hist_mode=channels,
            hist_background=args.hist_background,hist_opacity=args.hist_opacity,hist_position=args.hist_position,
            isp_selected=isp,preview_mode=args.preview_mode)
        started=perf_counter_ns()
        action=kind
        pending=pool.submit(fn,*params,**kwargs)

    cv2.namedWindow(TITLE,cv2.WINDOW_AUTOSIZE | cv2.WINDOW_GUI_NORMAL)
    try:
        cv2.setMouseCallback(TITLE,mouse)
        with ThreadPoolExecutor(max_workers=1) as pool:
            started=perf_counter_ns()
            if mode=='REVIEW':
                submit('still',session.take)
            while True:
                fresh=None
                if pending is not None and pending.done():
                    try:
                        result=pending.result()
                        if action in ('preview','tune','reference','still','new-save'):
                            if action in ('preview','tune') and (mode=='PAUSED' or stopping or
                                                                 (action=='preview' and (queued or editor))):
                                skipped+=1
                            else:
                                shown=result
                                fresh=action
                                metrics=shown.metrics
                                if action=='still':
                                    mode='REVIEW'
                                    fps=None
                                elif action=='new-save' and mode=='REFERENCE':
                                    mode='LIVE'
                                if action != 'preview' or perf_counter_ns() >= saved_until:
                                    status=''
                                if action=='tune':
                                    requested=None
                                if action!='preview':
                                    error_notice=''
                        elif action=='save':
                            status=f'Saved {result[0]}'
                            saved_until=perf_counter_ns()+2_000_000_000
                            print(status, flush=True)
                            if args.verbose:
                                print('Save timing (ns):', json.dumps(result[1]), flush=True)
                        elif action=='region':
                            status='AF region request updated'
                    except (ValueError,RuntimeError,OSError,cv2.error,KeyError) as exc:
                        error_notice=f'ERROR {action}: {exc}'
                        status=error_notice
                        print(status,flush=True)
                        if action in ('preview','tune'):
                            if mode != 'PAUSED':
                                mode='REVIEW'
                            requested=None
                        elif action=='reference':
                            mode='LIVE'
                        # A failed comparison/capture cannot publish the previous still as new.
                    pending=None
                    dirty=True
                if stopping:
                    if fresh=='new-save':
                        submit('save',session.save,shown,args.rotate)
                    if pending is None:
                        break
                    cv2.waitKey(15)
                    continue
                if sharpness is not None and mode == 'LIVE':
                    sample_time = perf_counter_ns()
                    if fresh in ('preview', 'tune'):
                        sharpness.observe(shown, regions.active, sample_time)
                    dirty |= sharpness.advance(sample_time)
                if dirty:
                    t=perf_counter_ns()
                    if shown is not None:
                        canvas,mapping=render(shown,regions.active,roi_view,hist,metrics,
                            error_notice or status,args,mode=mode,selected_isp=isp,
                            fps=fps if mode=='LIVE' else None,viewport=viewport,page=page,requested=requested,
                            sharpness=sharpness)
                    else:
                        size=regions.active.xywh[2:] if roi_view else regions.size
                        w,h=size[::-1] if args.rotate in (90,270) else size
                        panel_w = min(viewport[0], max(min(viewport[0], 780), args.display_width))
                        base, keys = status_rows(mode, session.cap.camera, args.preview_mode,
                                                 None, '', error_notice or status, args.show_keys)
                        panels = footer_panels(base, keys, [], panel_w, viewport[1], page, args.show_keys)
                        scale=min(args.display_width/w, panel_w/w, args.display_height/h,
                                  (viewport[1]-footer_height(panels))/h)
                        blank=np.zeros((max(1,round(h*scale)),max(1,round(w*scale)),3),np.uint8)
                        canvas=with_footer(blank,panels,panel_w)
                        mapping=None
                    if editor:
                        if editor=='menu':
                            prompt='White balance'
                            keys=(('A','Auto'), ('K','Lock displayed gains'), ('R','Enter gains'), ('Esc','Return'))
                        else:
                            prompt=f'{editor} > {edit_text}_'
                            keys=(('Enter','Apply'), ('Backspace','Delete'), ('Esc','Cancel'))
                        panel_w = canvas.shape[1]
                        panels = (draw_panel(panel_w, text_rows([(prompt,'notice')], panel_w)),
                                  static_panel(panel_w, command_rows(keys, panel_w)))
                        help_panel=with_footer(canvas[:0], panels, panel_w)
                        canvas[:len(help_panel)] = help_panel
                    cv2.imshow(TITLE,canvas)
                    rendered=perf_counter_ns()
                    display_ns=rendered-t
                    dirty=False
                t=perf_counter_ns()
                code=cv2.waitKey(10)
                now=perf_counter_ns()
                if fresh in ('preview','tune'):
                    display_times.append(rendered)
                    while len(display_times)>2 and rendered-display_times[0] > 1_500_000_000:
                        display_times.popleft()
                    elapsed=rendered-display_times[0]
                    fps=1e9*(len(display_times)-1)/elapsed if elapsed else None
                    session.preview_timing=dict(shown.timing,display_ns=display_ns,gui_event_ns=now-t,
                        cycle_ns=now-started,display_fps=fps,discarded_completed=skipped,
                        preview_stream=shown.camera_record.get('pixel_source','main'))
                elif fresh in ('still','new-save'):
                    shown.timing.update(display_ns=display_ns,gui_event_ns=now-t,cycle_ns=now-started)
                    if args.verbose:
                        print('Still timing (ns):', json.dumps(shown.timing), flush=True)
                    if fresh=='new-save':
                        status='SAVING'
                        dirty=True
                        submit('save',session.save,shown,args.rotate)
                # Open numeric entry immediately even while one preview request drains.
                if mode!='REFERENCE' and not editor and shown is not None and not queued and (pending is None or action=='preview') and code>=0:
                    shortcut=chr(code & 255).lower()
                    if shortcut in ('e','g','w'):
                        editor={'e':'EXP (us)','g':'AG','w':'menu'}[shortcut]
                        edit_text=''
                        edit_reference=shown
                        code=-1
                        dirty=True
                typed=None
                if editor and code>=0:
                    key=chr(code & 255).lower()
                    if code==27:
                        editor=None
                    elif editor=='menu':
                        if key=='r':
                            editor='Rgain,Bgain'
                            edit_text=''
                        elif key in ('k','a'):
                            typed=('wb-lock' if key=='k' else 'w',(edit_reference,None))
                            editor=None
                    elif code in (10,13):
                        try:
                            if editor=='Rgain,Bgain':
                                value=tuple(float(t) for t in edit_text.split(','))
                                if len(value)!=2 or not all(math.isfinite(v) and v>0 for v in value):
                                    raise ValueError()
                                name='wb'
                            elif editor=='EXP (us)':
                                value=int(edit_text)
                                if not 1<=value<=1000000:
                                    raise ValueError()
                                name='exp'
                            else:
                                value=float(edit_text)
                                if not math.isfinite(value) or value<=0:
                                    raise ValueError()
                                name='ag'
                            typed=(name,(edit_reference,value))
                            editor=None
                        except ValueError:
                            status='Invalid value; edit or press Esc'
                    elif code in (8,127):
                        edit_text=edit_text[:-1]
                    elif key in '0123456789.,e+-' and len(edit_text)<40:
                        edit_text+=key
                    code=-1
                    dirty=True
                try:
                    visible=cv2.getWindowProperty(TITLE,cv2.WND_PROP_VISIBLE)
                    seen_visible |= visible > 0
                    closing=code in (27,ord('q'),ord('Q')) or (visible == 0 and seen_visible)
                except cv2.error:
                    closing=True
                if closing:
                    stopping=True
                    queued.clear()
                if stopping:
                    if pending is None:
                        break
                    # Finish the one already submitted request before releasing the camera.
                    continue
                key=chr(code & 255).lower() if code>=0 else ''
                if typed:
                    command=typed
                elif editor:
                    command=None
                    mouse_rect=None
                elif mouse_rect:
                    command=('mouse',mouse_rect)
                    mouse_rect=None
                else:
                    command=(key,shown) if key else None
                    if key == '?' and shown is not None:
                        args.show_keys=not args.show_keys
                        page=0
                        dirty = True
                        command = None
                    elif key == '\t':
                        page+=1
                        dirty=True
                        command=None
                    elif key == 'p' and mode in ('LIVE','PAUSED') and shown is not None:
                        mode='PAUSED' if mode=='LIVE' else 'LIVE'
                        display_times.clear()
                        fps=None
                        error_notice=status=''
                        requested=None
                        anchor=None
                        dirty=True
                        command=None
                if command:
                    if len(queued)<12:
                        queued.append(command)
                        if command[0] in CAMERA_KEYS:
                            source,value=command[1] if isinstance(command[1],tuple) else (command[1],None)
                            if source is not None and mode == 'LIVE':
                                requested=requested_update(command[0],source,args,value)
                                error_notice=''
                                status='Updating camera controls'
                            dirty=True
                    else:
                        status='Input queue full; wait for pending action'
                        dirty=True
                if pending is not None:
                    continue
                if queued:
                    key,payload=queued.popleft()
                    try:
                        if mode=='REFERENCE' and key not in ('l',' ','\r','\n','s'):
                            continue
                        if key in ('u','o','b','mouse'):
                            previous_region=regions.active
                            if key=='mouse':
                                regions.draw(payload)
                            elif key=='u':
                                regions.toggle()
                            elif key=='o':
                                regions.reset()
                                roi_view=args.view=='roi'
                            else:
                                regions.select('fov')
                            if sharpness is not None and regions.active != previous_region:
                                sharpness.reset()
                            if regions.active.source=='fov':
                                roi_view=False
                            if shown:
                                region=regions.active
                                patch=crop_image(shown.image,stream_rect(region.xywh,region.size,shown.image.shape))
                                metrics=analyze_patch(patch,args.low,args.high)
                            if session.cap.af_supported:
                                submit('region',session.apply_af_region)
                        elif key=='r':
                            args.rotate=(args.rotate+90)%360
                            anchor=None
                        elif key=='t':
                            args.analysis='hide' if args.analysis=='show' else 'show'
                            page=0
                        elif key=='l':
                            mode='LIVE'
                            shown=mapping=None
                            display_times.clear()
                            fps=None
                            status='Waiting for LIVE frame'
                            error_notice=''
                        elif key=='x':
                            args.preview_mode='fast' if args.preview_mode=='verified' else 'verified'
                            if sharpness is not None:
                                sharpness.reset()
                            if mode=='LIVE':
                                shown=mapping=None
                                display_times.clear()
                                fps=None
                                status='Waiting for LIVE frame'
                                error_notice=''
                            else:
                                status=f'LIVE preview set to {args.preview_mode.upper()}'
                        elif key=='v':
                            if regions.active.source=='fov':
                                raise ValueError('ROI view requires an active ROI')
                            roi_view=not roi_view
                        elif key=='z':
                            sharpness=(SharpnessHistory(args.sharpness_seconds, sharpness_scope)
                                       if sharpness is None else None)
                        elif key=='n':
                            sharpness_scope='fov' if sharpness_scope=='active' else 'active'
                            if sharpness is not None:
                                sharpness=SharpnessHistory(args.sharpness_seconds, sharpness_scope)
                        elif key=='6':
                            args.sharpness_position=CORNERS[(CORNERS.index(args.sharpness_position)+1)%len(CORNERS)]
                        elif key in ('4','5'):
                            args.sharpness_opacity=max(0,min(100,args.sharpness_opacity+(5 if key=='5' else -5)))
                        elif key in ('\b','\x7f') and sharpness is not None:
                            sharpness.reset()
                        elif key=='h':
                            hist=channels if hist=='off' else 'off'
                        elif key=='j':
                            channels=HIST_MODES[(HIST_MODES.index(channels)+1)%len(HIST_MODES)]
                            hist=channels
                        elif key=='d':
                            args.hist_background='opaque' if args.hist_background=='overlay' else 'overlay'
                        elif key=='y':
                            args.hist_position=CORNERS[(CORNERS.index(args.hist_position)+1)%len(CORNERS)]
                        elif key in ('7','8'):
                            args.hist_opacity=max(0,min(100,args.hist_opacity+(5 if key=='8' else -5)))
                        elif key in (' ','\r','\n') or (key=='s' and mode in ('LIVE','REFERENCE')):
                            if payload is None and mode in ('LIVE','REFERENCE'):
                                raise ValueError('Wait until the camera frame is displayed')
                            if payload is not shown:
                                raise ValueError('Displayed reference changed; approve the current frame again')
                            kind='new-save' if key=='s' else 'still'
                            if mode=='LIVE' and args.preview_mode=='fast' and (kind=='still' or args.save_reference):
                                reference_action=kind
                                mode='REFERENCE'
                                shown=mapping=None
                                display_times.clear()
                                fps=None
                                submit('reference',session.preview)
                                status='Acquiring verified main reference'
                            else:
                                reference = payload if payload is not None and payload.camera_record['pixel_source']=='main' else None
                                kind = reference_action if mode=='REFERENCE' and key!='s' else kind
                                submit(kind, session.take, reference)
                                status='Waiting for verified still'
                            error_notice=''
                        elif key=='s':
                            if payload is None or payload is not shown:
                                raise ValueError('Wait for a displayed frame before saving.')
                            if mode=='PAUSED':
                                source = 'preview' if payload.camera_record['pixel_source']=='lores' else 'main frame'
                                status=f'Saving frozen {source}'
                                submit('save',session.save_paused,payload,regions.active,roi_view,args.rotate)
                            elif payload.camera_record['frame_role']=='still':
                                status='Saving reviewed still'
                                submit('save',session.save,payload,args.rotate)
                            else:
                                raise ValueError('Capture a reviewed still or pause the preview before saving.')
                            error_notice=''
                        elif key=='i' and selected:
                            isp=selected[(selected.index(isp)+1)%len(selected)]
                        elif key in ('e','g','w') and not isinstance(payload,tuple):
                            if shown is None:
                                raise ValueError('Wait for a verified frame')
                            editor={'e':'EXP (us)','g':'AG','w':'menu'}[key]
                            edit_reference=shown
                            edit_text=''
                        elif key in CAMERA_KEYS:
                            value=None
                            source=shown
                            if isinstance(payload,tuple):
                                source,value=payload
                            if shown is None:
                                raise ValueError('Wait for a verified frame')
                            fast=args.preview_mode=='fast'
                            if mode=='PAUSED':
                                raise ValueError('Resume live preview to change camera controls')
                            requested=requested_update(key,source,args,value)
                            submit('tune',tune,session,key,source,isp,value,fast=fast)
                            error_notice=''
                            mode='LIVE'
                            status='Updating camera controls' if fast else 'Settling and verifying camera controls'
                    except (ValueError,RuntimeError,OSError) as exc:
                        error_notice=f'ERROR: {exc}'
                        print(error_notice,flush=True)
                        status=error_notice
                        requested=None
                    dirty=True
                elif mode=='LIVE' and not editor:
                    submit('preview',session.fast_preview if args.preview_mode=='fast' else session.preview)
    finally:
        try:
            cv2.destroyWindow(TITLE)
        except cv2.error:
            pass  # Window manager already destroyed the native window.
        if args.verbose and hasattr(session, 'preview_timing'):
            print('Last displayed LIVE timing',json.dumps(session.preview_timing),flush=True)



