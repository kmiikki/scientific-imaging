"""Terminal session UI; a spawned OpenCV window shows the same capture stream."""
import argparse
from datetime import datetime
from pathlib import Path
import select
import shutil
import shlex
import signal
import sys
import time
import traceback

from camera_shared.backends.usb import camera_usb as usb
from camera_shared.terminal_output import resolve_output_level
from capture_common.values import number
from .spatial import add_spatial_arguments
from .readiness import Readiness,add_readiness_arguments
from . import __version__
from .cli import parser as legacy_parser
from .config import select_camera,select_mode,load_settings,INPUT_FORMATS
from .session import Session,arguments
from .integrity import add_policy_arguments,policy_from_args,WARNINGS


def parser():
    p=legacy_parser();p.description='Fixed-mode persistent USB capture, same-stream preview and FFV1/MKV clips.'
    p.add_argument('--preview',choices=('on','off'),default='on')
    p.add_argument('--motion-detectors',type=Path,help='named qualified motion resources; independent of preview')
    p.add_argument('--preview-fps',type=int,choices=(5,10,15,30),default=10)
    p.add_argument('--preview-width',type=int,default=640,help='aspect-preserving display width 64..3840')
    p.add_argument('--headless',action='store_true',help='consume preview without an OpenCV window')
    p.add_argument('--record-input',choices=('mjpeg','ffv1'),default='mjpeg',help='MJPEG broker default; ffv1 retains heavy continuous-encoder compatibility')
    p.add_argument('--auto-record',action='store_true',help='start after READY/setup; requires --duration')
    p.add_argument('--recordings',type=int,default=1,help='number of sequential clips in --auto-record mode')
    p.add_argument('--setup-seconds',type=float,default=0,help='optional preview interval before/between automated clips')
    p.add_argument('--finalize-timeout',type=float,default=180)
    add_policy_arguments(p)
    add_readiness_arguments(p)
    from .storage_camera import add_storage_arguments
    add_storage_arguments(p)
    add_spatial_arguments(p)
    p.add_argument('--preview-view',dest='preview_mode',choices=('follow','fov','roi'),default=argparse.SUPPRESS,help='display view; compatibility --preview-mode')
    p.add_argument('--audit-owner',action='store_true',help='record strace camera lifecycle (requires strace)')
    p.add_argument('--synthetic',action='store_true',help='camera-free testing input; does not discover/open USB hardware')
    for action in p._actions:
        if action.dest=='output':action.help='new session directory, never overwritten; contains record1.mkv/.pts/.json and session logs'
    p.add_argument('--video-config',type=Path,help='explicit video.json overlay after WD/P/GP discovery')
    original=p.parse_known_args
    def parse_known(argv=None,namespace=None):
        tokens=list(sys.argv[1:] if argv is None else argv)
        result,rest=original(tokens,namespace)
        result._config_cli_fields={action.dest for action in p._actions for opt in action.option_strings
                                   if any(t==opt or t.startswith(opt+'=') or (len(opt)==2 and action.nargs!=0 and t.startswith(opt) and len(t)>2) for t in tokens)}
        # argparse accepts unique long-option abbreviations. Preserve their
        # explicit ownership too, rather than letting file defaults replace them.
        for token in tokens:
            name=token.split('=',1)[0]
            if name.startswith('--') and name not in p._option_string_actions and p.allow_abbrev:
                matches={action.dest for action in p._actions for opt in action.option_strings if opt.startswith(name)}
                if len(matches)==1:result._config_cli_fields.update(matches)
        return result,rest
    p.parse_known_args=parse_known
    return p


def configure(args):
    from .video_config import apply
    from camera_shared.config_discovery import camera_tree,select_roi
    apply(args)
    tree,_,_=camera_tree(explicit=args.config)
    for key,dest in (('key','camera_key'),('device','device'),('by_id','device'),('serial','serial')):
        if getattr(args,dest) is None and key in tree.get('selector',{}):setattr(args,dest,tree['selector'][key])
    policy_from_args(args)
    Readiness(args.startup_warmup_seconds,args.control_settle_seconds,args.mode_settle_frames)
    duration=None if args.duration is None else number(args.duration,'Duration (s)',positive=True)
    if args.auto_record and duration is None:raise ValueError('--auto-record requires --duration')
    if args.recordings<1 or args.recordings>128:raise ValueError('--recordings must be 1..128')
    number(args.setup_seconds,'Setup seconds',minimum=0)
    number(args.finalize_timeout,'Finalize timeout',positive=True)
    folder=Path(args.output or datetime.now().strftime('vrecorder-session-%Y%m%d-%H%M%S'))
    a=arguments(['--output',str(folder),'--preview',args.preview,'--preview-fps',str(args.preview_fps),
                 '--record-input',args.record_input,'--analysis','off','--finalize-timeout',str(args.finalize_timeout)])
    a.storage_backend=args.storage_backend;a.storage_native=args.storage_native
    a.preview_width=getattr(args,"preview_width",640)
    a.motion_detectors=args.motion_detectors
    a.startup_warmup_seconds=args.startup_warmup_seconds;a.control_settle_seconds=args.control_settle_seconds;a.mode_settle_frames=args.mode_settle_frames
    a.integrity_policy=args.integrity_policy;a.max_corrupt_fraction=args.max_corrupt_fraction
    a.max_corrupt_frames=args.max_corrupt_frames;a.max_consecutive_corrupt_frames=args.max_consecutive_corrupt_frames
    a.roi_file=args.roi_file;a.recording_mode=args.recording_mode;a.preview_mode=args.preview_mode
    a.gui=not args.headless and args.preview=='on';a.audit_owner=args.audit_owner;a.synthetic=args.synthetic
    if args.synthetic:
        a.width=args.width or 160;a.height=args.height or 100;a.fps=args.fps or 60;a.fourcc='MJPG';a.input_format='mjpeg'
        number(a.width,'width',positive=True,integer=True);number(a.height,'height',positive=True,integer=True);number(a.fps,'FPS',positive=True)
    else:
        interactive=args.interactive or (sys.stdin.isatty() and not all(v is not None for v in (args.width,args.height,args.fourcc,args.fps)))
        camera=select_camera(usb.discover_cameras(),device=args.device,key=args.camera_key,serial=args.serial,interactive=interactive)
        settings,sources=load_settings(camera,args)
        mode=select_mode(usb.get_modes(camera),settings,interactive=interactive)
        if any(settings.get('transforms',{}).values()) or settings.get('geometry'):
            print('Inherited geometry/transforms are not applied.')
        if args.record_input=='mjpeg' and mode[2]!='MJPG':raise ValueError('MJPEG broker requires MJPG mode; choose MJPG or explicit --record-input ffv1 compatibility path')
        a.roi_config=settings.get('roi') if settings.get('use_roi') is not False and not args.roi_file else None
        a.camera=camera;a.settings=settings;a.mode=mode;a.device=camera['device']
        a.width,a.height,a.fourcc,a.fps=mode;a.input_format=INPUT_FORMATS[mode[2]]
    roi = select_roi(a.width,a.height,explicit=args.roi_file,embedded=getattr(a,'roi_config',None),
                     required=args.recording_mode=='roi',video=True)
    a.roi_config=roi.data;a.roi_file=None
    if roi.data is None and a.preview_mode=='roi':
        print('ROI unavailable; preview remains FOV:',roi.reason);a.preview_mode='fov'
    a.config_provenance=args.config_provenance;a.config_provenance['roi']=roi.summary()
    from camera_shared.preview_controls import dimensions
    effective=a.recording_mode if a.preview_mode=='follow' else a.preview_mode
    rect=roi.data['roi']['absolute'] if effective=='roi' and roi.data else dict(width=a.width,height=a.height)
    dimensions(rect['width'],rect['height'],a.preview_width)
    print(f'vrecorder-usb.py {__version__}')
    print(f'STORAGE {a.storage_backend}; no automatic fallback')
    print(f'SOURCE {a.width}x{a.height} {getattr(a,"fourcc","MJPG")} @{a.fps:g} fps')
    print(f'PREVIEW {a.preview}, {a.preview_fps} fps, width {a.preview_width}, {a.preview_mode}; headless={args.headless}')
    print(f'RECORDING {a.recording_mode.upper()} | ROI {roi.status if roi.data else "none"}')
    print('MOTION:',getattr(args,'motion_detectors',None) or 'unconfigured','| PROGRAM: manual startup')
    if args.verbose:
        for record in args.config_provenance['files']:
            print('Config:', record['path'], '[legacy]' if record['legacy'] else '')
        if not args.synthetic:
            print('Resolved settings:', settings)
    if roi.reason and roi.status != 'NOT_FOUND':
        print('WARNING: ROI:', roi.status, roi.reason, file=sys.stderr)
    if args.debug:
        print(f'Backend: Linux {"synthetic" if args.synthetic else "V4L2"}/FFmpeg; input {a.input_format}')
    return a,duration


def finalized(result):
    if result is None:return
    print('Finalized:',result['name'],result['session_status'],result.get('error') or '',flush=True)
    if result['session_status']=='completed':print('Recording completed clean',flush=True)
    elif result['session_status']==WARNINGS:
        info=result['integrity'];indices=', '.join(map(str,info['corrupt_frame_indices']))
        print('WARNING: Recording completed with integrity warnings. Video published successfully.',flush=True)
        print(f"  frames: {info['frames_total']}\n  corrupted frames: {info['corrupt_frames']}\n  corrupt fraction: {info['corrupt_fraction']*100:.5f} %\n  corrupt frame indices: {indices}\n  confirmed missing frames: {info['missing_frames'] if info['sequence_available'] else 'unknown'}\n  max timing interval: {info['timing_gaps']['max_interval_ms']} ms\n  configured corruption warning threshold: {info['policy']['max_corrupt_fraction']*100:g} %",flush=True)

        print('  alert severity:',info.get('warning_severity','within_tolerance'),flush=True)
        for reason in info.get('threshold_exceedances',[]):print('  threshold exceeded:',reason,flush=True)

def stop_recording(session):
    if session.gate.active:print('FINALIZING:',session.gate.active[1]['name'],flush=True)
    finalized(session.stop_recording())


def spatial_status(session):
    s=session.spatial.summary()
    print(f"Recording: {s['recording_mode'].upper()} | Preview: {s['preview_mode'].upper()} | Effective preview: {s['effective_preview_mode'].upper()}",flush=True)
    print(f"Source: {s['source_width']}x{s['source_height']} | Recorded geometry: {s['recorded_width']}x{s['recorded_height']} | Preview geometry before display scaling: {s['preview_width_before_scaling']}x{s['preview_height_before_scaling']}",flush=True)
    print('ROI x0/y0/width/height:',s['crop_bounds'],flush=True)


def display_status(session, *, verbose=False, preview_only=False):
    from camera_shared.preview_controls import render,controls
    preview=session.preview_status()
    if preview_only:return render({'PREVIEW':preview})
    a=session.args;s=session.spatial.summary();p=session.camera_program.status()
    motion=session.motion.status() if session.motion else {}
    blocks={'SOURCE':dict(camera=session.summary.get('camera',{}).get('name','synthetic' if a.synthetic else getattr(a,'device','unknown')),mode=f"{a.width}x{a.height} {getattr(a,'fourcc',None) or 'MJPG'} @{a.fps:g}",readiness=session.readiness.summary()['state'],controls=getattr(a,'settings',{}).get('exposure',{}),white_balance=getattr(a,'settings',{}).get('white_balance',{})),
            'PREVIEW':preview,
            'RECORDING':dict(state=session.gate.state,view=s['recording_mode'],geometry=f"{s['recorded_width']}x{s['recorded_height']}",clip=session.gate.active[1]['name'] if session.gate.active else 'none'),
            'MOTION':dict(configured=bool(session.motion),detectors=', '.join(getattr(a,'motion_resources',{})) or 'none',armed=bool(session.motion and session.motion.producer.binding),analysis=[f'{k}: {v.analysis_width}px @{float(v.analysis_fps):g} fps; ROI {"configured" if v.roi_json else "FOV"}' for k,v in getattr(a,'motion_resources',{}).items()],error=motion.get('error'),state={k:v.get('state_after',v.get('result')) for k,v in motion.get('detectors',{}).items()}),
            'PROGRAM':{k:p.get(k) for k in ('state','phase_id','phase_generation','capture')}}
    blocks['SOURCE'].pop('controls',None);blocks['SOURCE'].pop('white_balance',None)
    blocks['SOURCE'].update(controls(getattr(a,'settings',{})))
    if not verbose:
        blocks['PREVIEW'].pop('gui_process_alive',None)
    blocks['PROGRAM']['legacy_program']=getattr(session.program,'state','inactive') if hasattr(session,'program') else 'inactive'
    if verbose:
        blocks['SOURCE']['owner_generation']=session.owner_generation
        blocks['PROGRAM']['pending']=p.get('active_operation')
    return render(blocks,verbose=verbose,provenance=getattr(a,'config_provenance',{}))


def preview_command(session, parts):
    if not parts or parts[0]!='preview':return False
    if parts==['preview','status']:print(display_status(session,preview_only=True),flush=True)
    elif parts in (['preview','on'],['preview','off']):session.set_preview(parts[1]=='on')
    elif len(parts)==3 and parts[1] in ('width','fps'):
        session.configure_preview_display(**{parts[1]:parts[2]})
    elif len(parts)==3 and parts[1]=='view':
        if parts[2] not in ('follow','fov','roi'):raise ValueError('preview view must be follow/fov/roi')
        return spatial_command(session,['preview',parts[2]])
    elif len(parts)==2 and parts[1] in ('follow','fov','roi'):return spatial_command(session,parts)
    else:raise ValueError('preview on/off | view follow/fov/roi | fps VALUE | width PIXELS | status')
    return True


def spatial_command(session,parts):
    if parts in (['preview','roi'],['recording','roi']) and session.spatial.rectangle is None:
        print('ROI unavailable: view unchanged (FOV).',flush=True);return True
    if len(parts)==2 and parts[0]=='preview' and parts[1] in ('follow','fov','roi'):
        session.set_preview_mode(parts[1])
    elif len(parts)==2 and parts[0]=='recording' and parts[1] in ('fov','roi'):
        finalized(session.set_recording_mode(parts[1]))
    elif parts==['roi','show']:pass
    elif len(parts)==3 and parts[:2]==['roi','load']:
        if getattr(getattr(session,'camera_program',None),'plan',None) is not None:
            raise RuntimeError('ROI resource bound to camera-program; reload requires a fresh unbound session')
        session.load_roi(parts[2])
    else:return False
    spatial_status(session);return True


def run_ui(session,args,duration):
    print('READY / OPEN_PREVIEW. start [NAME] | stop | preview follow/fov/roi | recording fov/roi | roi show/load FILE | fps VALUE | camera-program load/start/pause/resume/stop/status | trigger NAME | program load/start/pause/resume/stop/status | preview on/off/view/fps/width/status | status [verbose] | close',flush=True)
    if args.auto_record:
        session.wait(args.setup_seconds,'setup')
        for index in range(args.recordings):
            session.start_recording('record'+str(index+1))
            deadline=time.monotonic()+15
            while session.gate.state=='ARMING':
                if time.monotonic()>deadline:raise TimeoutError('record keyframe startup timeout')
                session.wait(.05,'arming')
            if session.gate.state!='RECORDING':raise RuntimeError('record startup failed')
            print('RECORDING:',session.gate.active[1]['name'],flush=True)
            remaining=duration
            if session.gate.storage_factory is not None:
                remaining=max(0,duration-(time.monotonic()-session.gate.active[1]['recording_began_monotonic_s']))
            session.wait(remaining,'record');stop_recording(session)
            session.wait(args.setup_seconds,'between')
        return
    seen_transition=None;manual_futures=[];seen_canonical_records=0
    while True:
        # Polling preserves timed-stop/source-failure observation without a stdin thread.
        session.wait(.1,'ui')
        for result in session.gate.records[seen_canonical_records:]:
            if result.get('camera_program'):finalized(result)
        seen_canonical_records=len(session.gate.records)
        pending_futures=[]
        for future in manual_futures:
            if not future.done():pending_futures.append(future);continue
            try:finalized(future.result())
            except Exception as exc:print('Transition failed:',exc,flush=True)
        manual_futures=pending_futures
        active=session.engine.status()['active']
        if active and active['id']!=seen_transition:
            print('Transition:',active['id'],active['source'],active['values'],flush=True);seen_transition=active['id']
        if session.gate.state=='RECORDING' and duration is not None:
            elapsed=(time.monotonic()-session.gate.active[1]['recording_began_monotonic_s'] if session.gate.storage_factory is not None else time.time()-session.gate.active[1]['recording_began_epoch_s'])
            if elapsed>=duration:
                stop_recording(session)
        if session.gate.state=='ARMING' and time.time()-session.gate.active[1]['started_epoch_s']>15:
            with session.gate.lock:session.gate.fail('record keyframe startup timeout')
        if not select.select([sys.stdin],[],[],0)[0]:continue
        line=sys.stdin.readline()
        if not line:return
        try:parts=shlex.split(line)
        except ValueError as exc:
            print('Command error:',exc,flush=True);continue
        if not parts:continue
        try:
            if parts[0]=='start' and len(parts)<=2:
                name=parts[1] if len(parts)==2 else session.next_clip_name()
                session.start_recording(name);print('ARMING:',name,flush=True)
            elif parts==['stop']:stop_recording(session)
            elif len(parts)==2 and parts[0]=='fps':
                future=session.engine.request({'fps':float(parts[1])},wait=False);manual_futures.append(future)
                print('FPS transition requested:',parts[1],flush=True)
            elif parts and parts[0]=='camera-program':
                if len(parts)==3 and parts[1]=='load':session.camera_program.load(parts[2])
                elif len(parts)==2 and parts[1] in ('start','pause','resume','stop'):getattr(session.camera_program,parts[1])()
                elif parts!=['camera-program','status']:raise ValueError('camera-program load FILE | start | pause | resume | stop | status')
                print(session.camera_program.status(),flush=True)
            elif len(parts)==2 and parts[0]=='trigger':
                result=session.camera_program.trigger(parts[1])
                print('Trigger:',result.reason,flush=True)
            elif parts and parts[0]=='program':
                if parts!=['program','status'] and session.camera_program.owns_capture:raise RuntimeError('stop camera-program before legacy program commands')
                if len(parts)==3 and parts[1]=='load':session.program.load(parts[2])
                elif len(parts)==2 and parts[1] in ('start','pause','resume','stop'):getattr(session.program,parts[1])()
                elif parts!=['program','status']:raise ValueError('program load FILE | start | pause | resume | stop | status')
                print(session.program.status(),flush=True)
            elif parts in (['status'],['status','verbose']):print(display_status(session,verbose=len(parts)>1),flush=True)
            elif preview_command(session,parts):pass
            elif spatial_command(session,parts):pass
            elif len(parts)==2 and parts[0]=='preview' and parts[1] in ('on','off'):session.set_preview(parts[1]=='on')
            elif parts in (['close'],['exit'],['q']):return
            else:print('start [NAME] | stop | preview follow/fov/roi | recording fov/roi | roi show/load FILE | fps VALUE | camera-program load/start/pause/resume/stop/status | trigger NAME | program load/start/pause/resume/stop/status | preview on/off/view/fps/width/status | status [verbose] | close',flush=True)
        except (ValueError,RuntimeError,OSError) as exc:print('Command error:',exc,flush=True)


def main(argv=None):
    args=resolve_output_level(parser().parse_args(argv));session=None;failure=None;old={}
    normal_stop = False
    try:
        if not sys.platform.startswith('linux'):raise ValueError('This capture application supports Linux/V4L2; Windows shared code is unchanged')
        required=['ffmpeg','ffprobe','/usr/bin/time']+([] if args.synthetic else ['v4l2-ctl'])+(['strace'] if args.audit_owner else [])
        for executable in required:
            if shutil.which(executable) is None:raise ValueError('Required executable missing: '+executable)
        config,duration=configure(args)
        def interrupt(signum,frame):raise KeyboardInterrupt()
        for sig in (signal.SIGINT,signal.SIGTERM):old[sig]=signal.signal(sig,interrupt)
        session=Session(config);session.summary['version']=__version__;session.open()
        run_ui(session,args,duration)
        normal_stop = True
    except KeyboardInterrupt:
        normal_stop = True
        print('Closing session safely.',flush=True)
    except BaseException as exc:
        failure=str(exc) or type(exc).__name__
        if session is not None:
            session.gate.source_failed(failure)
        if not isinstance(exc, Exception):
            raise
        print('ERROR:',failure,file=sys.stderr,flush=True)
        if args.debug:
            traceback.print_exc()
    finally:
        if session is not None:
            try:session.close(normal_stop=normal_stop)
            except Exception as exc:failure=failure or str(exc);print('ERROR closing:',exc,file=sys.stderr)
        for sig,handler in old.items():signal.signal(sig,handler)
    return int(bool(failure or (session and (session.gate.owner_error or any(r['session_status']=='failed' for r in session.gate.records) or session.summary.get('camera_program',{}).get('state')=='FAILED'))))
