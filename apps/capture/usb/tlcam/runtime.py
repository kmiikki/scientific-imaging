"""Timelapse runner with an injected camera backend (USB by default)."""
from datetime import datetime
import json
from copy import deepcopy
import queue
import signal
import sys
import threading
import time
from capture_common.clock import SessionClock, CycleTiming, initial_sync, get_sec_fractions
from tlcam.config import camera_complete
from tlcam.simulation import make_scheduler
from tlcam.storage import SessionStorage
from camera_shared.preview import Preview as SharedPreview
from camera_shared.settle import crop, settle
from camera_shared.errors import AcquisitionError, CameraDisconnected
from camera_shared.backends import get_backend
from capture_common.values import ConfigError
from tlcam.display import capture_line
from tlcam.terminal import Terminal
from tlcam.live import LiveControl
from tlcam.events import parse_command
from camera_shared.errors import ControlFatal
from capture_common.values import seconds as D


def require_capture_support(settings,backend=None):
    if not camera_complete(settings):
        raise ConfigError('Camera settings are incomplete. Supply --camera or a complete --tlconfig (resolution, stream, exposure and white balance).')
    (backend or get_backend()).validate(settings['camera']['settings'])
    if settings['integration']['enabled']:
        raise ConfigError('IoT transport is not implemented; standalone capture requires integration.enabled=false.')




class Preview(SharedPreview):
    def __init__(self,enabled,fps,*,width=None,view="follow"):
        super().__init__(enabled,fps,title="tlcam-usb preview",width=width,view=view)


def open_startup_preview(preview,camera,settings):
    """Show an actual camera frame before Start capture, and report GUI failure."""
    if not preview.enabled:return
    cs=settings['camera']['settings']
    exposure_s=cs.get('exposure',{}).get('exposure_ms',0)/1000
    deadline=time.perf_counter()+max(3,2*exposure_s+2/cs['stream']['fps'])
    try:
        _,_,frame=camera.get(deadline=deadline)
    except AcquisitionError as exc:
        preview.enabled=False
        preview.report(f'Preview unavailable before capture: {exc}')
        return
    preview.show_raw(frame,0,settings)
    # Let the window manager apply the requested size before terminal output
    # and the start prompt. This is before session time synchronization.
    for _ in range(10):
        if preview.window is None:break
        preview.poll(10)
    preview.last=float('-inf')  # allow an immediate update after startup
    if preview.window:
        preview.report('Preview window opened; F: fullscreen, SPACE: ROI/FOV, Esc/Q: close preview. Live updates are capped at 2 fps by default.')


def ask_start_capture(preview,camera,settings,stop,*,read=input):
    """Keep an open preview responsive until the start question is answered."""
    prompt='\nStart capture? [Y/n]: '
    if stop.is_set():raise InterruptedError('Stopped before capture')
    replies=queue.Queue(maxsize=1)
    def receive_answer():
        try:replies.put((read(prompt),None))
        except BaseException as exc:replies.put((None,exc))
    threading.Thread(target=receive_answer,name='tlcam-start-answer',daemon=True).start()
    cs=settings['camera']['settings']
    exposure_s=cs.get('exposure',{}).get('exposure_ms',0)/1000
    budget=max(3,2*exposure_s+2/cs['stream']['fps'])
    next_frame=time.perf_counter()+1/preview.fps
    while not stop.is_set():
        try:answer,error=replies.get_nowait()
        except queue.Empty:pass
        else:
            preview.last=float('-inf')
            if error is not None:raise error
            return answer
        preview.poll()
        if preview.window and time.perf_counter()>=next_frame:
            try:
                _,_,frame=camera.get(deadline=time.perf_counter()+budget)
                preview.show_raw(frame,time.perf_counter(),settings)
            except AcquisitionError as exc:
                preview.close()
                preview.report(f'Preview unavailable before capture: {exc}')
            next_frame=time.perf_counter()+1/preview.fps
        stop.wait(.02)
    raise InterruptedError('Stopped before capture')



def capture_loop(settings,camera,storage,clock,stop,*,terminal=None,preview=None,reopen=None):
    """Protected image cycles plus serial command application and bounded settle."""
    from camera_shared.camera_preview import transform_image
    from camera_shared.detection import Detector
    machine=make_scheduler(settings)
    machine.recoverable_errors=0;machine.failed_writes=0;machine.timing_warnings=0
    from tlcam.capture_timing import CaptureWindow, LagDiagnostics, estimate_capture_budget
    lag=LagDiagnostics();previous_cycle_completion=None
    storage.counter=clock.counter
    terminal=terminal or Terminal(False)
    preview=preview or Preview(False,2)
    preview.report=lambda text:terminal.emit(text,essential=True)
    live=LiveControl(machine,storage,terminal,preview,settings,clock)
    detector=Detector(settings['detection'])
    c=settings['capture'];cs=settings['camera']['settings']
    last_readback=0.;attempt_id=0;reason=None
    next_detect=0.;last_acquisition=.1;rule_id=None
    settling=None
    control_state_known=True
    from tlcam.program_adapter import TimelapseProgramAdapter, CONFLICTS
    program=TimelapseProgramAdapter(machine,settings,storage,clock,
        healthy=lambda:control_state_known and not getattr(camera,'broken',False),stop_requested=stop.is_set)
    live.program=program

    def annotate_start(row,a,request_start,*,basis='application_acquisition_dispatch'):
        """Available app dispatch/selection time, never sensor exposure-start."""
        data=dict(cycle=a.cycle,target_s=None if a.scheduled is None else str(a.scheduled),
                  grid_origin_s=None if a.grid is None else str(a.grid.origin),
                  interval_s=None if a.grid is None else str(a.grid.interval),
                  scheduler_wake_s=loop_wake,scheduler_dispatch_s=str(a.start),capture_start_s=str(a.start),
                  acquisition_request_start_s=request_start,timestamp_basis=basis,
                  capture_budget_basis='manual_exposure_plus_source_period' if cs.get('exposure',{}).get('auto') is False else 'source_period_ae_estimate',
                  acquisition_duration_s=None,encode_duration_s=None,write_duration_s=None,frame_received_s=None,
                  exposure_ms=cs.get('exposure',{}).get('exposure_ms') if cs.get('exposure',{}).get('auto') is False else None,
                  previous_cycle_completion_s=previous_cycle_completion,continued=True)
        if a.scheduled is not None:
            data.update(machine.capture_window.classify(a.start,a.scheduled,a.grid.interval))
            data['lag_trend']=lag.observe(data['lateness_s'],a.timing_id,machine.capture_window.on_time_tolerance_s)
            if data['timing_classification']=='MISSED':raise RuntimeError('Expired cycle passed capture admission')
            if data['timing_classification']=='DELAYED':machine.timing_warnings+=1
        else:data.update(timing_classification='UNSCHEDULED',lag_trend='UNSCHEDULED')
        machine.latest_timing_classification=data['timing_classification'];machine.latest_lag_trend=data['lag_trend']
        row.update({k:data.get(k,'') for k in ('capture_start_s','lateness_s','relative_lateness','timing_classification','lag_trend','capture_budget_s','latest_start_s')})
        row['timing']=data

    def annotate_completion(row):
        data=row['timing'];data.update(image_completion_s=clock.now(),**storage.last_save_timing)
        if row['timing_classification']=='DELAYED':
            terminal.emit(f"Capture cycle {row['cycle']} DELAYED: {row['lateness_s']} s ({row['lag_trend']}); original grid retained.",essential=True)

    def frame_budget():
        exp=cs.get('exposure',{}).get('exposure_ms',0)/1000
        return max(3,2*exp+2/cs['stream']['fps'])
    def flush_events():
        nonlocal next_detect
        events=machine.events[:];machine.events.clear()
        for e in events:
            storage.event(e['time_s'],e['kind'],e,machine.cycle)
            if e['kind']=='event_rejected':terminal.emit(f"Schedule/runtime event rejected: {e['action']}: {e['result']}",essential=True)
            if e['kind']=='reference_reset':detector.reset();next_detect=clock.now()
    def control_command(event):
        nonlocal cs,settling,next_detect,attempt_id,control_state_known
        use_settle=event.data['settle']
        if use_settle is None:use_settle=machine.runtime_settle
        old=deepcopy(cs)
        if use_settle:
            machine.queue(clock.now(),'settle_start');machine.advance(clock.now())
        try:reply=camera.change(event.action,event.data['value'],deadline=clock.counter()+15)
        except (AcquisitionError,ControlFatal) as exc:
            control_state_known=False
            detail=f'Control operation failed; restoring previous settings by reopening: {exc}'
            terminal.emit(detail,essential=True)
            storage.event(clock.now(),'control_error',detail,machine.cycle,source='live',result='ERROR')
            # Do not count a control exception as a failed frame. No write to cs
            # was committed; reopen applies the previous accepted configuration.
            attempt_id+=1
            recover(exc,control_only=True)
            if use_settle:
                machine.queue(clock.now(),'settle_end');machine.advance(clock.now())
            return
        result=reply['result']
        if result=='REJECTED':
            terminal.emit('Camera command rejected: '+reply['error'],essential=True)
            if use_settle:machine.queue(clock.now(),'settle_end');machine.advance(clock.now())
        else:
            cs=deepcopy(reply['settings']);settings['camera']['settings']=cs
            detector.reset();next_detect=clock.now()
            if result=='OK':
                storage.settings_changed(clock.now(),cs,reply['values'])
                machine.advance(clock.now())
                storage.final_changes.record(machine,'camera.settings',old,cs)
                exp=cs.get('exposure',{})
                if exp.get('auto') is False and machine.effective_interval is not None and exp.get('exposure_ms',0)/1000>=float(machine.effective_interval):
                    terminal.emit('Warning: exposure alone reaches/exceeds the active interval; expect overruns.',essential=True)
            storage.readback(reply['at']-clock.origin,machine.cycle,reply['values'],reply['source'])
            terminal.emit(f'{event.text}: {result}'+(' — '+reply['error'] if reply.get('error') else ''),essential=True)
            for notice in reply.get('notices',[]):
                terminal.emit(notice,essential=True)
                storage.event(clock.now(),'control_notice',notice,machine.cycle,source=reply['source'])
            if use_settle:
                settling=dict(deadline=clock.counter()+c['settle']['timeout_s'],previous=None,frame_id=None,stable=0,frames=0)
            else:settling=None
        detail=event.text+(' — '+reply['error'] if reply.get('error') else '')
        storage.event(clock.now(),event.action,detail,machine.cycle,source='live',old=old,new=reply.get('settings'),result=result)
        if result in ('OK','ROLLED_BACK'):
            program.reset_motion()
            attempt_id+=1
            try:
                fid,received,raw=camera.get(deadline=clock.counter()+frame_budget())
                machine.failures.fresh_frame()
                storage.event(clock.now(),'stream_health',f'Fresh frame after {event.text}',machine.cycle,result='OK')
            except AcquisitionError as exc:
                storage.event(clock.now(),'stream_health',f'Control {result}; stream health check failed after {event.text}: {exc}',machine.cycle,result='ERROR')
                terminal.emit(f'Stream health check failed after {event.text} (control {result}): {exc}',essential=True)
                recover(exc)
    def end_settle(stable):
        nonlocal settling,next_detect
        storage.event(clock.now(),'settle_end',dict(stable=stable,frames=settling['frames']),machine.cycle)
        if not stable:terminal.emit('Settle image timeout; verified controls remain active.',essential=True)
        machine.queue(clock.now(),'settle_end');machine.advance(clock.now())
        settling=None;detector.reset();next_detect=clock.now();program.reset_motion()
    def recover(error,a=None,row=None,*,control_only=False):
        nonlocal camera,attempt_id,settling,next_detect,control_state_known
        machine.recoverable_errors+=1
        if a is not None:
            storage.event(clock.now(),'capture_failed',f'category=acquisition scheduled_s={a.scheduled} number={a.number} continued=False\n{error}',a.cycle,result='WARNING')
            if row and 'timing' in row:
                row['timing'].update(acquisition_failure=str(error),acquisition_duration_s=clock.now()-row['timing']['acquisition_request_start_s'],continued=False)
            storage.record_image(row)
            machine.finish(clock.now(),saved=False,failure_id=attempt_id)
        elif not control_only and machine.failures.failed(attempt_id):machine.stopped='camera_failures'
        if not control_only:
            kind='camera_disappeared' if isinstance(error,CameraDisconnected) else 'camera_error'
            storage.event(clock.now(),kind,str(error),machine.cycle,result='ERROR')
            terminal.emit(f'Camera failure ({machine.failures.count}/{c["camera_failure_limit"]}): {error}',essential=True)
        camera.close()
        while not machine.stopped and not stop.is_set():
            attempt_id+=1
            phase='open'
            storage.event(clock.now(),'camera_reopen_attempt',{'failure_count':machine.failures.count,'limit':c['camera_failure_limit']},machine.cycle,result='STARTED')
            terminal.emit(f'Camera recovery attempt ({machine.failures.count+1}/{c["camera_failure_limit"]}): reopening camera.',essential=True)
            try:
                if reopen is None:raise AcquisitionError('Camera recovery is unavailable')
                camera=reopen()
                info=getattr(camera,'info',{})
                diagnostics=info.get('control_diagnostics')
                if diagnostics:
                    storage.event(clock.now(),'control_diagnostics',diagnostics,machine.cycle,source=info['source'])
                    storage.readback(clock.now(),machine.cycle,info['controls'],info['source'])
                    for notice in info.get('warnings',[]):
                        terminal.emit(f'Camera notice: {notice}',essential=True)
                        storage.event(clock.now(),'control_notice',notice,machine.cycle,source=info['source'])
                phase='settle'
                terminal.emit('Camera reopened; waiting for fresh frames and settle.',essential=True)
                result=settle(camera,c['settle'],settings['roi'],cancel=stop.is_set,on_frame=machine.failures.fresh_frame)
                machine.failures.fresh_frame()
                control_state_known=True
                machine.camera_recovered(clock.now())
                detector.reset();next_detect=clock.now();program.reset_motion()
                storage.event(clock.now(),'camera_recovered',result,machine.cycle)
                terminal.emit('Camera recovered; capture continues.',essential=True)
                if settling is not None:end_settle(result['stable'])
                break
            except AcquisitionError as exc:
                camera.close()
                if machine.failures.failed(attempt_id):machine.stopped='camera_failures'
                detail=f'{phase}: {exc}'
                if isinstance(exc,CameraDisconnected):
                    storage.event(clock.now(),'camera_disappeared',detail,machine.cycle,result='ERROR')
                storage.event(clock.now(),'camera_reopen_failed',detail,machine.cycle,result='ERROR')
                terminal.emit(f'Camera failure ({machine.failures.count}/{c["camera_failure_limit"]}) during recovery {phase}: {exc}',essential=True)
        if machine.stopped=='camera_failures':
            terminal.emit(f'Camera failure limit reached ({machine.failures.count}/{c["camera_failure_limit"]}); ending capture session. Camera state is unverified; no automatic AE/AWB reset is attempted.',essential=True)
        flush_events()
    def observation(raw,frame_id,received,save_planned):
        nonlocal next_detect
        if machine.motion is None or 'settle' in machine.pauses:return None
        rid=machine.motion['id']
        obs=detector.analyze(crop(raw,settings['roi']),frame_id,received)
        next_detect=received+settings['detection']['interval_s']
        if obs['result']=='not_evaluated':return None
        fresh=not machine.burst or machine.active_rule['id']!=rid
        machine.queue(max(machine.time,D(received)),'detection',result=obs['result'],received_s=received,rule_id=rid,image_saved=save_planned,source='detector')
        return (obs,rid) if fresh and obs['result']=='detected' else None
    def save_pair(pair):
        if pair is None:return
        obs,rid=pair
        # Only save pairs for a trigger actually accepted by the scheduler.
        accepted=any(e['kind']=='motion_trigger' and e.get('rule_id')==rid for e in machine.events)
        if not accepted:return
        if machine.pauses:
            storage.event(clock.now(),'motion_pair_suppressed','Automatic saving paused',machine.cycle)
            return
        receipt = clock.sample()
        storage.detection_pair(obs, rid, storage.settings_id, receipt.timestamp - receipt.elapsed_s)
    try:
        while not machine.stopped:
            a=None;loop_wake=clock.now()
            if stop.is_set():
                if program.owns_capture:program.stop('application_close');program.poll()
                machine.stopped='requested';break
            for event in terminal.drain():
                if isinstance(event,str):event=parse_command(event)
                if event:
                    try:
                        if event.action=='camera-program':
                            command=event.data['command']
                            if command in ('load','detectors'):getattr(program,command)(event.data['path'])
                            elif command=='status':terminal.emit(str(program.status()),essential=True)
                            else:getattr(program,command)()
                            terminal.emit(event.text+': OK',essential=True)
                        elif event.action=='trigger':
                            ingress={}
                            if 'program_context' in event.data:
                                ingress=dict(context=event.data['program_context'],received_ns=event.data['received_monotonic_ns'])
                            program.trigger(event.data['name'],**ingress)
                        elif program.owns_capture and event.action in CONFLICTS:
                            raise ValueError('canonical camera-program owns saving/cadence; use camera-program commands')
                        else:
                            if program.owns_capture and event.action=='quit':program.stop('application_close')
                            live.apply(event)
                    except ValueError as exc:
                        terminal.emit(f'Command error: {exc}',essential=True)
                        storage.event(clock.now(),'command_rejected',str(exc),machine.cycle,source='live',result='REJECTED')
            machine.advance(clock.now())
            if machine.stopped:break
            if settling is None and live.camera_commands:
                control_command(live.camera_commands.popleft())
                machine.advance(clock.now())
            if machine.stopped:break
            if settling is None:program.poll()
            if hasattr(terminal,'set_program_context'):terminal.set_program_context(program.ingress_context())
            if program.coordinator and program.status()['state']=='FAILED':
                machine.stopped='camera_program_failed';break
            # A new rule gets a fresh reference, without disturbing an old hold.
            current_rule=machine.motion['id'] if machine.motion else None
            if current_rule!=rule_id:
                detector.reset();next_detect=clock.now();program.reset_motion();rule_id=current_rule
                if rule_id is not None:storage.enable_motion(clock.now(),settings['detection'])
            flush_events()
            if settling is not None:
                if clock.counter()>=settling['deadline']:
                    if not settling['frames']:
                        attempt_id+=1
                        recover(AcquisitionError('No frame within runtime settle budget'));continue
                    end_settle(False)
                else:
                    attempt_id+=1
                    try:fid,received,raw=camera.get(deadline=min(settling['deadline'],clock.counter()+frame_budget()))
                    except AcquisitionError as exc:recover(exc);continue
                    machine.failures.fresh_frame()
                    if received>settling['deadline']:continue
                    if fid==settling['frame_id']:continue
                    settling['frame_id']=fid
                    means=crop(raw,settings['roi']).mean(axis=(0,1))
                    previous=settling['previous'];settling['frames']+=1
                    if previous is not None:settling['stable']=settling['stable']+1 if abs(means-previous).max()<=c['settle']['threshold'] else 0
                    settling['previous']=means
                    machine.advance(clock.now())
                    if not c['settle']['image_check'] or settling['stable']>=c['settle']['comparisons']:end_settle(True)
                live.snapshot();preview.poll();continue
            machine.capture_window=CaptureWindow(estimate_capture_budget(cs))
            machine.discard_expired()
            now=clock.now();target=machine.next_capture
            capture_due=target is not None and float(target)<=now
            canonical_detect_due=program.motion_due()
            detect_due=machine.motion is not None and next_detect<=now
            preview_due=preview.enabled and now-preview.last>=1/preview.fps
            # Reuse normal capture frames; avoid a separate read just before a slot.
            defer_detection=not capture_due and detect_due and target is not None and float(target)-now<=max(last_acquisition,cs.get('exposure',{}).get('exposure_ms',0)/1000)
            if capture_due or canonical_detect_due or detect_due and not defer_detection:
                timing=CycleTiming(clock)
                a=machine.begin(timing.start.elapsed_s) if capture_due else None
                program_image=program.image_context() if a else None
                row=None
                if a:
                    row=dict(ts_iso=timing.start.ts_iso,timestamp=f'{timing.start.timestamp:.6f}',time=f'{timing.start.elapsed_s:.9f}',
                        cycle=a.cycle,timing_id=a.timing_id,number=a.number,filename='',scheduled_s='' if a.scheduled is None else str(a.scheduled),
                        frame_received_s='',interval_s='' if machine.effective_interval is None else str(machine.effective_interval),latency_s='',
                        settings_id=storage.settings_id,detection_settings_id=1,trigger=a.trigger,status='ACQUISITION_ERROR')
                    annotate_start(row,a,timing.start.elapsed_s)
                if capture_due and a is None and not (canonical_detect_due or detect_due):continue
                attempt_id+=1
                try:fid,received,raw=camera.get(deadline=clock.counter()+frame_budget())
                except AcquisitionError as exc:recover(exc,a,row);continue
                machine.failures.fresh_frame()
                received_s=received-clock.origin
                last_acquisition=max(.001,clock.now()-timing.start.elapsed_s)
                pair=None
                if canonical_detect_due:program.observe_motion(raw,fid,int(received*1_000_000_000))
                if detect_due:
                    pair=observation(raw,fid,received_s,a is not None)
                if a is None:
                    machine.advance(clock.now())
                    selection=clock.sample()
                    a=machine.begin(selection.elapsed_s)
                    if a:
                        row=dict(ts_iso=selection.ts_iso,timestamp=f'{selection.timestamp:.6f}',time=f'{selection.elapsed_s:.9f}',
                            cycle=a.cycle,timing_id=a.timing_id,number=a.number,filename='',scheduled_s='' if a.scheduled is None else str(a.scheduled),
                            interval_s='' if machine.effective_interval is None else str(machine.effective_interval),settings_id=storage.settings_id,
                            detection_settings_id=1,trigger=a.trigger,status='ACQUISITION_ERROR',latency_s='')
                        annotate_start(row,a,timing.start.elapsed_s,basis='delivered_frame_selection')
                if a:
                    row['timing'].update(frame_received_s=received_s,acquisition_complete_s=clock.now(),acquisition_duration_s=clock.now()-timing.start.elapsed_s)
                    prepare_start=clock.now();storage.last_save_timing={}
                    from capture_common.robustness import require_usable_output
                    import cv2
                    stage='encode'
                    try:
                        pixels=transform_image(crop(raw,settings['roi']),cs.get('transforms',{}),cs.get('geometry',{}))
                        row['frame_received_s']=f'{received_s:.9f}'
                        row['timing']['prepare_duration_s']=clock.now()-prepare_start
                        stage='save'
                        receipt = clock.sample()
                        frame_epoch = receipt.timestamp + received_s - receipt.elapsed_s
                        row['frame_received_at'] = datetime.fromtimestamp(frame_epoch).astimezone().isoformat(
                            timespec='microseconds')
                        row['filename'] = storage.save_image(a.number, pixels, row['frame_received_at'], a.cycle)
                        row['sha256'] = storage.last_image_sha256
                    except (ValueError,OSError,cv2.error) as exc:
                        if stage=='save' and isinstance(exc,(ValueError,cv2.error)):stage='encode'
                        # Retire one slot; do not invoke camera reconnect for a disk/encode error.
                        attempted=storage.directory/f"{storage.o['prefix']}{a.number:0{storage.o['digits']}d}.{storage.o['format']}"
                        try:require_usable_output(ValueError(str(exc)) if isinstance(exc,cv2.error) else exc,storage.directory,attempted_path=attempted)
                        except Exception:
                            storage.event(clock.now(),'capture_failed',dict(category=stage,reason=str(exc),scheduled_s=str(a.scheduled),number=a.number,continued=False),a.cycle,result='FAILED')
                            raise
                        row['status']='SAVE_ERROR' if stage=='save' else 'ENCODE_ERROR'
                        row['latency_s']=f'{timing.image_saved():.9f}'
                        if program_image is not None:row['camera_program']=program_image
                        annotate_completion(row)
                        machine.finish(clock.now(),saved=False)
                        machine.recoverable_errors+=1
                        if isinstance(exc,OSError):machine.failed_writes+=1
                        storage.record_image(row)
                        storage.event(clock.now(),'capture_failed',dict(category=stage,reason=str(exc),scheduled_s=str(a.scheduled),number=a.number,continued=True),a.cycle,result='WARNING')
                        terminal.emit(f'Capture cycle {a.cycle} missed ({stage}): {exc}; next normal slot continues.',essential=True)
                        # Admission, not save completion, determines missed future slots.
                        machine.discard_expired(reason='failed_capture_overrun')
                    else:
                        row['latency_s']=f'{timing.image_saved():.9f}'
                        row['status']='OK'
                        annotate_completion(row)
                        if program_image is not None:row['camera_program']=program_image
                        machine.finish(clock.now(),saved=True)
                        storage.record_image(row)
                        preview.show_raw(raw,clock.now(),settings,pixels=pixels)
                        terminal.emit(capture_line(row,pretty=settings.get('terminal',{}).get('pretty',False)))
                        if clock.now()-last_readback>=1 and not stop.is_set():
                            try:
                                rb=camera.readback(deadline=clock.counter()+frame_budget())
                                storage.readback(rb['at']-clock.origin,a.cycle,rb['values'],rb['source'])
                            except (AcquisitionError,OSError) as exc:
                                storage.event(clock.now(),'readback_error',str(exc),a.cycle)
                                storage.readback(clock.now(),a.cycle,dict.fromkeys(('exposure_ms','gain','ct','rgain','bgain')),'unavailable')
                            last_readback=clock.now()
                elif preview_due:
                    preview.show_raw(raw,clock.now(),settings)
                save_pair(pair)
                if a:storage.readback(clock.now(),a.cycle,{'cycle_end_s':clock.now()},'runtime')
            elif preview_due:
                # The camera has one owner. Skip optional reads near an upcoming
                # schedule event; its read may block for the entire frame budget.
                wakeup=machine.next_wakeup()
                if wakeup is None or float(wakeup)-now>frame_budget()+.1:
                    attempt_id+=1
                    try:fid,received,raw=camera.get(deadline=clock.counter()+frame_budget())
                    except AcquisitionError as exc:recover(exc);continue
                    machine.failures.fresh_frame()
                    last_acquisition=max(.001,clock.now()-now)
                    preview.show_raw(raw,clock.now(),settings)
            preview.poll();flush_events();live.snapshot()
            program.poll()
            if hasattr(terminal,'set_program_context'):terminal.set_program_context(program.ingress_context())
            # Scheduling is deliberately last, after output, pair storage/readback.
            # Only completed capture cycles invoke overrun accounting; a detector
            # read just before a slot must not turn ordinary wakeup jitter into drops.
            if capture_due or 'a' in locals() and a is not None:
                for _ in range(4):
                    machine.finalize_wait(clock.now())
                    if not machine.events:break
                    flush_events()
            else:machine.advance(clock.now())
            if a is not None:previous_cycle_completion=clock.now()
            a=None
            target=machine.next_wakeup()
            candidates=[float(target)] if target is not None else []
            if machine.motion and not defer_detection:candidates.append(next_detect)
            if preview.enabled and preview.last!=float('-inf'):
                preview_at=preview.last+1/preview.fps
                if preview_at>clock.now():candidates.append(preview_at)
            delay=max(0,min(.05,min(candidates)-clock.now())) if candidates else .05
            if delay:stop.wait(delay)
        reason=machine.stopped or 'requested'
        return machine
    except InterruptedError:
        machine.stopped='requested';reason='requested';return machine
    except BaseException as exc:
        program.fail(str(exc))
        reason='camera_control_error' if isinstance(exc,ControlFatal) else 'runtime_error'
        try:storage.event(clock.now(),reason,str(exc),machine.cycle,result='FAILED')
        except Exception:pass  # Preserve the original error if storage itself failed.
        raise
    finally:
        try:
            # An exception during save/log may leave Scheduler's protected attempt.
            # Retire its bookkeeping as failed before program cleanup; do not save again.
            if program.owns_capture and machine.attempt is not None:
                machine.finish(clock.now(),saved=False)
            if program.owns_capture:
                if machine.stopped=='camera_failures':program.fail('camera failure limit reached')
                program.close(reason or 'application_close')
                if program.status()['state']=='FAILED' and machine.stopped!='camera_failures':
                    machine.stopped='camera_program_failed';reason='camera_program_failed'
            flush_events()
            for event in list(live.camera_commands)+list(terminal.drain()):
                storage.event(clock.now(),'command_cancelled',str(event),machine.cycle,source='live',result='SESSION_ENDED')
            # Unknown hardware state must never become a reusable configuration.
            storage.document['session']['control_state_verified']=control_state_known
            storage.document['session']['camera_failure_streak']=machine.failures.count
            storage.document['session']['camera_exit_policy']='leave_last_state'
            if control_state_known and reason in ('max_frames','duration','number_limit','requested','camera_failures'):
                storage.save_final(machine,settings,preview)
            storage.finish(machine,reason or 'runtime_error',clock.now())
        finally:
            try:camera.close()
            finally:
                preview.close();terminal.close()


def run(resolved,*,interactive=None,backend=None,verbose=False,debug=False):
    backend=backend or get_backend()
    settings=resolved.settings
    if interactive is True:
        from tlcam.interactive import setup
        resolved=setup(resolved)
        settings=resolved.settings
    require_capture_support(settings,backend)
    # Check dependencies before opening the camera or creating output files.
    try:
        import cv2
        import PIL
    except ImportError as exc:
        raise ConfigError('USB capture needs OpenCV, NumPy and Pillow in this Python environment. See requirements.txt.') from exc
    if not settings['capture']['auto_start_capture'] and not sys.stdin.isatty():
        raise ConfigError('Start capture requires a terminal; use --auto-start for unattended capture.')
    identity=backend.select(settings['camera']['selector'])
    if not settings['camera']['selector']:
        selector={k:identity[k] for k in ('key','serial','by_id','instance_id') if identity.get(k)}
        if not selector and identity.get('device'): selector={'device':identity['device']}
        settings['camera']['selector']=selector
    stop=threading.Event()
    old=signal.getsignal(signal.SIGINT)
    signal.signal(signal.SIGINT,lambda *_:stop.set())
    camera=None; storage=None; preview=None; terminal=None
    generation=0
    def open_camera():
        nonlocal generation
        generation+=1
        return backend.open(identity,settings['camera']['settings'],generation=generation)
    try:
        print(f'Opening {backend.name} camera and applying settings.\n',flush=True)
        limit=settings['capture']['camera_failure_limit']
        for failed in range(limit):
            try:
                camera=open_camera()
                for warning in camera.info.get('warnings',[]):
                    print(f'Camera notice: {warning}',flush=True)
                    if warning not in resolved.warnings:resolved.warnings.append(warning)
                print(f"Settling image (maximum {settings['capture']['settle']['timeout_s']:g} s).",flush=True)
                result=settle(camera,settings['capture']['settle'],settings['roi'],cancel=stop.is_set)
                break
            except AcquisitionError as exc:
                if camera: camera.close()
                print(f'Camera startup failed ({failed+1}/{limit}): {exc}',flush=True)
                if failed+1==limit: raise
                if stop.is_set(): raise InterruptedError('Stopped during startup')
        if not result['stable']:
            resolved.warnings.append('Image did not stabilize within the settle budget; verified camera settings will be used.')
        from tlcam.cli import summary
        print(f"\nSettle: {'stable' if result['stable'] else 'image timeout'}; {result['frames']} fresh frames")
        preview_options={}
        if settings['preview'].get('width') is not None:preview_options['width']=settings['preview']['width']
        if settings['preview'].get('view','follow') != 'follow':preview_options['view']=settings['preview']['view']
        if settings['preview'].get('view')=='roi' and settings['roi'] is None:
            print('ROI unavailable; preview remains FOV');settings['preview']['view']='fov';preview_options['view']='fov'
        preview=Preview(settings['preview']['enabled'],settings['preview']['max_fps'],**preview_options)
        if hasattr(preview,'configure_display'):preview.configure_display(settings=settings)
        open_startup_preview(preview,camera,settings)
        storage=SessionStorage(resolved,identity,camera.info)
        storage.readback(None,'',camera.info['controls'],camera.info['source'])
        print(f'\nSession directory:\n{storage.directory}\nRun metadata: {storage.meta_path.name}')
        ready=deepcopy(resolved)
        ready.deferred=[]
        ready.settings['preview']['enabled']=preview.enabled
        print('\nActive capture settings\n')
        summary(ready, sys.stdout, verbose=verbose)
        if debug:
            print('Backend startup:', json.dumps({'camera': identity, 'acquisition': camera.info}, default=str))
        print(flush=True)
        if not settings['capture']['auto_start_capture']:
            if not sys.stdin.isatty():
                raise ConfigError('Start capture requires a terminal; use --auto-start for unattended capture.')
            if ask_start_capture(preview,camera,settings,stop).strip().lower() not in ('','y','yes'):
                storage.document['session']['state']='cancelled'
                storage._json()
                return 0
        if stop.is_set(): return 0
        print('\nStop with Ctrl+C (current image will be completed).\nTAB opens the live command line. Type help or ? for commands.\n')
        storage.started()
        # Load transforms before alignment; no module loading before first read.
        from camera_shared.camera_preview import transform_image
        from camera_shared.detection import Detector
        print('Synchronizing time.',flush=True)
        terminal=Terminal(sys.stdin.isatty()).start()
        initial_sync(get_sec_fractions)
        clock=SessionClock()
        machine=capture_loop(settings,camera,storage,clock,stop,terminal=terminal,preview=preview,reopen=open_camera)
        print(f'\nCapture ended: {machine.stopped}.\nImages: {machine.saved}; failed: {machine.failed}; dropped: {machine.dropped}.')
        if storage.final_path:print(f'Final settings: {storage.final_path}')
        return 0 if machine.stopped not in ('camera_failures','camera_program_failed') else 2
    except InterruptedError:
        print('\nCapture cancelled.')
        return 0
    finally:
        signal.signal(signal.SIGINT,old)
        if camera: camera.close()
        if terminal: terminal.close()
        if storage: storage.close()
        if preview: preview.close()
