"""HighGUI still review. Mouse coordinates map to the rendered image only."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import math
import json
from time import perf_counter_ns

import cv2
import numpy as np
from camera_shared.camera_preview import crop_image, rotate_image
from . import ISP_NAMES, VERSION
from .regions import stream_rect
from .review import analyze, set_isp

TITLE = f'cam-imgcheck {VERSION}'
KEY_GUIDE = (
    'Space / Enter   Capture still      S   Save reviewed still      P   Capture + save      L   Live      X   LIVE mode      Q / Esc   Quit',
    'R   Rotate 90 CW      U   ROI source      V   ROI zoom      O   Reset ROI/view      B   Full field',
    'T   Analysis text      H   Histogram      J   Channels      D   Background      Y   Corner      7 / 8   Opacity',
    '+ / -   Exposure      E   Exact exposure      1 / 2   Gain      G   Exact gain      0   AE      K   Lock EXP/AG/WB',
    'W   White balance (R enters gains)      F / C / M   AF single / continuous / lock      [ / ]   Lens',
    'I   Select ISP control      , / .   Adjust ISP      Mouse drag   Manual ROI      ?   Close guide',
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


def render(shot, region, roi_view, hist, metrics, status, args, *, mode='REVIEW', fps=None, selected_isp=None):
    view = region if roi_view else None
    xywh = view.xywh if view else (0,0,*region.size)
    w,h = xywh[2:]
    portrait_turn = args.rotate in (90,270)
    oriented_w,oriented_h = (h,w) if portrait_turn else (w,h)
    scale = min(args.display_width/oriented_w, args.display_height/oriented_h)
    width,height = max(1,round(oriented_w*scale)), max(1,round(oriented_h*scale))
    mapping = ViewMap(xywh,width,height,args.rotate)
    # Resize the native crop and its border together, then turn only the display copy.
    scaled_w,scaled_h = (height,width) if portrait_turn else (width,height)
    display = cv2.resize(crop_image(shot.image,stream_rect(xywh,region.size,shot.image.shape)),
                         (scaled_w,scaled_h),
                         interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_NEAREST)
    if region.source != 'fov':
        x,y,rw,rh = region.xywh
        if roi_view:
            first,last=(0,0),(scaled_w-1,scaled_h-1)
        else:
            first=(x*scaled_w//w,y*scaled_h//h)
            last=(((x+rw)*scaled_w+w-1)//w-1,((y+rh)*scaled_h+h-1)//h-1)
        cv2.rectangle(display,first,last,(255,255,0) if region.source=='json' else (0,255,0),1)
    display=rotate_image(display,args.rotate)
    record=shot.camera_record
    md=record['frame_metadata']
    exp=record['exposure']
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
    label = mode
    if mode == 'LIVE':
        label += f' {args.preview_mode.upper()}'
    lines=[
        f'{label}   {camera["model"]} #{camera["num"]}     EXP us  {exposure}     AG  {gain}     req / actual',
        f'{status or "READY"}     {args.rotate} deg CW     ? keys',
    ]
    if args.analysis=='show' and metrics is not None:
        wb=record['white_balance']
        focus=record['af']
        target = (f'{shot.saved_area.source} {shot.saved_area.xywh}'
                  if mode == 'REVIEW' and record['frame_role'] == 'still' else 'P: new still')
        speed=f'   {fps:.2f} displayed fps' if fps is not None else ''
        sensor=record.get('sensor_mode',{})
        lines.extend([
            f'Analysis  {region.source} {region.xywh}   View  {"ROI" if roi_view else "FOV"}   Save  {target}',
            f'Main  {region.size}   Sensor  {sensor.get("size")} {sensor.get("bit_depth")} bit{speed}',
            f'Y mean  FOV {shot.metrics["fov_bw_mean"]:.2f}   area {metrics["bw_mean"]:.2f}   Sharpness  {number(metrics["sharpness"])}   Clipped  {metrics["clipped_percent"]:.2f}%',
            f'AF  {focus.get("method")}   Lens D (req / actual)  {number(focus.get("requested_lens_position"))} / {number(md.get("LensPosition"))}   state {md.get("AfState")}   window {record["af_window"]["status"]}',
            f'WB  {wb["mode"]}   R/B (req / actual)  {wb.get("requested_colour_gains")} / {md.get("ColourGains")}',
            f'Digital gain  {number(md.get("DigitalGain"))}   f/ (operator) {args.aperture}   ISP  {selected_isp or "--"}  {record["isp_requested"].get(selected_isp)} / {md.get(selected_isp)}',
        ])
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
    if args.show_keys:
        lines.extend(KEY_GUIDE)
    hist_mode = 'RGB+GRAY' if hist is True else hist
    if metrics is not None and hist_mode and hist_mode!='off':
        histogram(display,metrics,hist_mode,args.hist_background,args.hist_opacity,args.hist_position)
    return with_footer(display,lines), mapping


def with_footer(display,lines):
    height,width=display.shape[:2]
    # Size the footer from visible lines only. Keep portrait views compact.
    font=cv2.FONT_HERSHEY_SIMPLEX
    scales=[.60,.52]+[.46]*(len(lines)-2)
    widths=[cv2.getTextSize(line,font,scale,1)[0][0] for line,scale in zip(lines,scales)]
    panel_w=max(width,min(1120,max(widths)+16))
    spacing = 22 if len(lines) <= 2 else 20
    canvas=np.zeros((height+spacing*len(lines)+6,panel_w,3),np.uint8)
    canvas[:height,:width]=display
    for i,(line,scale) in enumerate(zip(lines,scales)):
        color=(125,210,255) if i==1 and ('ERROR' in line or 'deviation' in line) else (235,235,235)
        cv2.putText(canvas,line,(7,height+17+i*spacing),font,scale,color,1,cv2.LINE_AA)
    return canvas


def control(cap, key):
    if key in ('+','=','-'):
        cap.step_exposure(-1 if key=='-' else 1)
    elif key=='0':
        cap.set_exposure(None)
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


def tune(session, key, shown, isp, value=None):
    cap=session.cap
    md=shown.camera_record['frame_metadata']
    if key in ('+','=','-'):
        direction=-1 if key=='-' else 1
        requested=round(md['ExposureTime']*2**(direction*session.args.ev_step))
        lo,hi=cap.exposure_limits
        if not lo<=requested<=hi:
            raise ValueError(f'Exposure step requests {requested} us outside mode limits {lo}..{hi}')
        cap.step_exposure(direction,ev=session.args.ev_step,observed_us=md['ExposureTime'])
    elif key=='exp':
        cap.set_exposure(value/1000)
    elif key in ('1','2','ag','k'):
        gain=float(md['AnalogueGain'])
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
        control(cap,key)
    return session.preview()


def run_gui(session):
    args,regions=session.args,session.regions
    mode='REVIEW' if args.no_live else 'LIVE'
    hist=args.hist_mode or 'RGB+GRAY'
    channels='RGB+GRAY' if hist=='off' else hist
    if args.hide_histogram:
        hist='off'
    roi_view=args.view=='roi'
    shown=mapping=anchor=mouse_rect=None
    pending=None
    reference_action=None
    queued=deque()
    action=None
    status='Waiting for camera frame'
    dirty=True
    error_notice=''
    request_label=f'EXP us  {session.cap.manual_us or "auto"} / ...     AG  {session.cap.fixed_gain or "auto"} / ...'
    previous_display=None
    fps=None
    editor=None
    edit_text=''
    edit_reference=None
    skipped=0
    stopping=False
    selected=[k for k in ISP_NAMES if k in session.cap.controls]
    isp=args.isp_select or (selected[0] if selected else None)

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

    def submit(kind,fn,*params):
        nonlocal pending,action,started
        session.presentation.update(rotate=args.rotate,analysis=args.analysis,view='roi' if roi_view else 'fov',hist_visible=hist!='off',hist_mode=channels,
            hist_background=args.hist_background,hist_opacity=args.hist_opacity,hist_position=args.hist_position,
            isp_selected=isp,preview_mode=args.preview_mode)
        started=perf_counter_ns()
        action=kind
        pending=pool.submit(fn,*params)

    cv2.namedWindow(TITLE,cv2.WINDOW_AUTOSIZE)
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
                            if action=='preview' and (queued or stopping or editor):
                                skipped+=1
                            else:
                                shown=result
                                fresh=action
                                metrics=shown.metrics
                                if action=='still':
                                    mode='REVIEW'
                                elif action=='new-save' and mode=='REFERENCE':
                                    mode='LIVE'
                                status=('Verified main reference: Enter / Space / P approves, L cancels'
                                        if action=='reference' else 'READY')
                                exp=result.camera_record['exposure']
                                request_label=f'EXP us  {exp["requested_us"] or "auto"} / ...     AG  {exp["requested_analogue_gain"] or "auto"} / ...'
                                if action!='preview':
                                    error_notice=''
                        elif action=='save':
                            status=f'Saved {result[0]}'
                            print(status,json.dumps(result[1]),flush=True)
                        elif action=='region':
                            status='AF region request updated'
                    except (ValueError,RuntimeError,OSError,cv2.error,KeyError) as exc:
                        error_notice=f'ERROR {action}: {exc}'
                        status=error_notice
                        print(status,flush=True)
                        if action in ('preview','tune'):
                            mode='REVIEW'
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
                if dirty:
                    t=perf_counter_ns()
                    waiting=bool(queued and queued[0][0] in CAMERA_KEYS)
                    if shown is not None and not waiting:
                        canvas,mapping=render(shown,regions.active,roi_view,hist,metrics,
                            error_notice or status,args,mode=mode,selected_isp=isp,
                            fps=fps if mode=='LIVE' else None)
                    else:
                        size=regions.active.xywh[2:] if roi_view else regions.size
                        w,h=size[::-1] if args.rotate in (90,270) else size
                        scale=min(args.display_width/w,args.display_height/h)
                        blank=np.zeros((max(1,round(h*scale)),max(1,round(w*scale)),3),np.uint8)
                        camera=session.cap.camera
                        message='Waiting for verified control update' if waiting else (error_notice or status)
                        label=f'LIVE {args.preview_mode.upper()}' if mode=='LIVE' else mode
                        canvas=with_footer(blank,[f'{label}   {camera["model"]} #{camera["num"]}     {request_label}',message])
                        mapping=None
                    if editor:
                        prompt=('White balance: A auto | K lock displayed R,B | R enter R,B | Esc return'
                                if editor=='menu' else f'{editor} > {edit_text}_    Enter apply | Backspace | Esc cancel')
                        cv2.rectangle(canvas,(0,0),(canvas.shape[1]-1,44),(20,20,20),-1)
                        cv2.putText(canvas,prompt,(8,29),cv2.FONT_HERSHEY_SIMPLEX,.58,(250,250,250),1)
                    cv2.imshow(TITLE,canvas)
                    rendered=perf_counter_ns()
                    display_ns=rendered-t
                    dirty=False
                t=perf_counter_ns()
                code=cv2.waitKey(15)
                now=perf_counter_ns()
                if fresh in ('preview','tune'):
                    fps=1e9/(rendered-previous_display) if previous_display is not None else None
                    previous_display=rendered
                    session.preview_timing=dict(shown.timing,display_ns=display_ns,gui_event_ns=now-t,
                        cycle_ns=now-started,display_fps=fps,discarded_completed=skipped,
                        preview_stream=shown.camera_record.get('pixel_source','main'))
                elif fresh in ('still','new-save'):
                    shown.timing.update(display_ns=display_ns,gui_event_ns=now-t,cycle_ns=now-started)
                    print('still timing_ns',json.dumps(shown.timing),flush=True)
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
                    closing=code in (27,ord('q'),ord('Q')) or cv2.getWindowProperty(TITLE,cv2.WND_PROP_VISIBLE)<1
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
                    if key == 's' and mode == 'LIVE':
                        error_notice = 'LIVE: press P to capture and save a new still.'
                        dirty = True
                        command = None
                if command:
                    if len(queued)<12:
                        queued.append(command)
                        if command[0] in CAMERA_KEYS:
                            dirty=True
                    else:
                        status='Input queue full; wait for pending action'
                        dirty=True
                if pending is not None:
                    continue
                if queued:
                    key,payload=queued.popleft()
                    try:
                        if mode=='REFERENCE' and key not in ('l',' ','\r','\n','p'):
                            continue
                        if key in ('u','o','b','mouse'):
                            if key=='mouse':
                                regions.draw(payload)
                            elif key=='u':
                                regions.toggle()
                            elif key=='o':
                                regions.reset()
                                roi_view=args.view=='roi'
                            else:
                                regions.select('fov')
                            if regions.active.source=='fov':
                                roi_view=False
                            if shown:
                                metrics=(None if shown.camera_record.get('pixel_source')=='lores'
                                         else analyze(shown.image,regions.active,args.low,args.high))
                            if session.cap.af_supported:
                                submit('region',session.apply_af_region)
                        elif key=='r':
                            args.rotate=(args.rotate+90)%360
                            anchor=None
                        elif key=='t':
                            args.analysis='hide' if args.analysis=='show' else 'show'
                        elif key=='?':
                            args.show_keys=not args.show_keys
                        elif key=='l':
                            mode='LIVE'
                            shown=mapping=None
                            previous_display=fps=None
                            status='Waiting for LIVE frame'
                            error_notice=''
                        elif key=='x':
                            args.preview_mode='fast' if args.preview_mode=='verified' else 'verified'
                            if mode=='LIVE':
                                shown=mapping=None
                                previous_display=fps=None
                                status='Waiting for LIVE frame'
                                error_notice=''
                            else:
                                status=f'LIVE preview set to {args.preview_mode.upper()}'
                        elif key=='v':
                            if regions.active.source=='fov':
                                raise ValueError('ROI view requires an active ROI')
                            roi_view=not roi_view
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
                        elif key in (' ','\r','\n','p'):
                            if payload is None and mode in ('LIVE','REFERENCE'):
                                raise ValueError('Wait until the camera frame is displayed')
                            if payload is not shown:
                                raise ValueError('Displayed reference changed; approve the current frame again')
                            kind='new-save' if key=='p' else 'still'
                            if mode=='LIVE' and args.preview_mode=='fast':
                                reference_action=kind
                                mode='REFERENCE'
                                shown=mapping=None
                                previous_display=fps=None
                                submit('reference',session.preview)
                                status='Acquiring verified main reference'
                            else:
                                submit(reference_action if mode=='REFERENCE' else kind,session.take,payload)
                                status='Waiting for verified still'
                            error_notice=''
                        elif key=='s':
                            if mode != 'REVIEW':
                                raise ValueError('LIVE: press P to capture and save a new still.')
                            if payload is None or payload is not shown or payload.camera_record['frame_role'] != 'still':
                                raise ValueError('Wait for a reviewed still before saving.')
                            status='SAVING'
                            error_notice=''
                            submit('save',session.save,payload,args.rotate)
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
                            submit('tune',tune,session,key,source,isp,value)
                            error_notice=''
                            shown=mapping=None
                            mode='LIVE'
                            previous_display=None
                            md=source.camera_record['frame_metadata']
                            requested=value
                            if key in ('+','=','-'):
                                requested=round(md['ExposureTime']*2**((-1 if key=='-' else 1)*args.ev_step))
                            elif key in ('1','2'):
                                requested=md['AnalogueGain']*2**((-1 if key=='1' else 1)*args.ev_step)
                            label='EXP us' if key in ('+','=','-','exp') else 'AG' if key in ('1','2','ag') else key
                            exp=source.camera_record['exposure']
                            e=requested if label=='EXP us' else exp['requested_us']
                            g=requested if label=='AG' else exp['requested_analogue_gain']
                            request_label=f'EXP us  {e or "auto"} / ...     AG  {g or "auto"} / ...'
                            status=f'Settling {label}: requested {requested}; actual pending'
                    except (ValueError,RuntimeError,OSError) as exc:
                        error_notice=f'ERROR: {exc}'
                        print(error_notice,flush=True)
                        status=error_notice
                    dirty=True
                elif mode=='LIVE' and not editor:
                    submit('preview',session.fast_preview if args.preview_mode=='fast' else session.preview)
    finally:
        try:
            cv2.destroyWindow(TITLE)
        except cv2.error:
            pass  # Window manager already destroyed the native window.
        if hasattr(session,'preview_timing'):
            print('Last displayed LIVE timing',json.dumps(session.preview_timing),flush=True)



