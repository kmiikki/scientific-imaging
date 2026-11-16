"""Canonical video-program adapter. All effects use Session's existing engine."""
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from enum import Enum
from fractions import Fraction
import math
import threading
import time
import uuid
from capture_common.program import load_program, compile_program
from capture_common.program.coordinator import Coordinator
from capture_common.program.runtime_model import State, ApplyRequest, ApplyReceipt, TriggerOccurrence, InputDecision
from .integrity import WARNINGS

LIVE = frozenset((State.ACTIVE,State.PAUSED,State.TRANSITIONING,State.STOPPING))
NAMES={'fps':'fps','recording_view':'recording','preview_view':'preview'}


def json_value(value):
    """Exact logical times remain ratios in app provenance; not capture timestamps."""
    if isinstance(value,Fraction):return dict(numerator=value.numerator,denominator=value.denominator)
    if isinstance(value,Enum):return value.value
    if is_dataclass(value):return {f.name:json_value(getattr(value,f.name)) for f in fields(value)}
    if isinstance(value,Mapping):return {k:json_value(v) for k,v in value.items()}
    if isinstance(value,(list,tuple)):return [json_value(v) for v in value]
    return value


def receipt_value(value):
    # Common receipts use the same exact payload vocabulary as compiled plans.
    if isinstance(value,float):return Fraction(str(value))
    if isinstance(value,Mapping):return {k:receipt_value(v) for k,v in value.items()}
    if isinstance(value,(tuple,list)):return tuple(receipt_value(v) for v in value)
    return value


def runtime_values(settings):
    return {NAMES[k]:float(v) if k=='fps' else v for k,v in settings.items()}


from camera_shared.motion import validate_trigger


class VideoProfile:
    """Pure logical video.v1 validation; backend/resource checks stay in adapter."""
    id='video.v1';version=1;capture_domain='video'
    supported_fields=frozenset(NAMES)
    def __init__(self,resources=None):self.resources=resources or {}
    def normalize_settings(self,settings,*,path):
        if set(settings)-self.supported_fields:raise ValueError('unsupported canonical video field')
        for k,v in settings.items():
            if k=='fps':
                if not isinstance(v,Fraction) or v<=0:raise ValueError('fps must be positive exact number')
                try:finite=math.isfinite(float(v))
                except OverflowError:finite=False
                if not finite:raise ValueError('fps outside backend numeric range')
            elif k=='recording_view' and v not in ('fov','roi'):raise ValueError('invalid recording_view')
            elif k=='preview_view' and v not in ('follow','fov','roi'):raise ValueError('invalid preview_view')
        return dict(settings)
    normalize_patch=normalize_settings
    def validate_state(self,settings,*,capture,path):
        self.normalize_settings(settings,path=path)
        if capture and not self.supported_fields<=settings.keys():raise ValueError('capture phase requires fps/recording_view/preview_view')
    def validate_ramp(self,parameter,*,path):
        if parameter!='fps':raise ValueError('only fps ramps supported')
    def normalize_trigger(self,trigger,*,path):
        return validate_trigger(trigger,self.resources)


class VideoProgramAdapter:
    def __init__(self,session,*,clock=time.monotonic_ns,id_factory=lambda:uuid.uuid4().hex):
        self.session=session;self.clock=clock;self.id_factory=id_factory
        self.lock=threading.RLock();self.coordinator=None;self.plan=None
        self.request=None;self.future=None;self.entry_context=None;self.closed=False
        self.last_serial=0;self.occurrence_serial=0;self.record_cursor=0
        self.cleanup_error=None;self.cleanup_done=False;self.pending_failure=None
        # Compatible with gate finalization + owner shutdown/readback/new-mode waits.
        self.timeout_ns=int((session.gate.finalize_timeout+120)*1_000_000_000)

    @property
    def owns_capture(self):
        with self.lock:return bool(self.coordinator and self.coordinator.snapshot().state in LIVE)

    def admit(self,source,provenance):
        with self.lock:
            if self.coordinator and self.coordinator.snapshot().state==State.FAILED:
                raise RuntimeError('failed canonical execution requires a fresh session')
            if self.owns_capture and source=='program' and 'camera_program' not in provenance:
                raise RuntimeError('canonical camera-program and legacy Program v1 cannot execute together')

    def _healthy(self):
        s=self.session
        if s.closed or s.gate.owner_error:raise RuntimeError(s.gate.owner_error or 'session closed')
        if s.process is None or s.bridge is None or s.process.poll() is not None or s.bridge.poll() is not None:
            raise RuntimeError('capture owner/demux unavailable')

    def preflight(self,plan):
        self._healthy()
        if plan.capture_domain!='video' or plan.profile!='video.v1':raise ValueError('adapter requires video/video.v1')
        for trigger in plan.triggers:validate_trigger(trigger,getattr(self.session.args,'motion_resources',{}))
        if any(t.source=='motion' for t in plan.triggers):
            import cv2, numpy
            if not getattr(self.session,'motion',None) or self.session.motion.error:raise ValueError('motion binding unavailable')
        if self.session.program.state in ('running','paused'):raise RuntimeError('stop legacy Program v1 before canonical execution')
        for phase in plan.phases:
            state=dict(phase.entry_settings)
            if state:self.session.validate_transition(runtime_values(state))
            for event in phase.events:
                state.update(event.set)
                self.session.validate_transition(runtime_values(state))
        # Resolution/fourcc come exclusively from Session; no canonical field can change them.

    def load(self,path):
        with self.lock:
            if self.owns_capture or self.future or (self.coordinator and self.coordinator.snapshot().state==State.FAILED):
                raise RuntimeError('stop/finish execution first; failed execution requires a fresh session')
            plan=compile_program(load_program(path),{'video.v1':VideoProfile(getattr(self.session.args,'motion_resources',{}))})
            self.preflight(plan)
            self.plan=plan
            self.coordinator=Coordinator(plan,clock=self.clock,id_factory=self.id_factory,apply_timeout_ns=self.timeout_ns)
            self.entry_context=None;self.last_serial=0;self.cleanup_done=False;self.cleanup_error=None
            self._persist()

    def start(self):
        with self.lock:
            if not self.coordinator:raise RuntimeError('camera-program load FILE first')
            self.preflight(self.plan)
            with self.session.engine.cv:
                if self.session.engine.active or self.session.engine.pending:raise RuntimeError('wait for engine quiescence')
            if self.session.gate.state!='OPEN_PREVIEW':raise RuntimeError('canonical start requires idle OPEN_PREVIEW')
            self.session.readiness.require_ready()
            self.record_cursor=len(self.session.gate.records)
            self.request=self.coordinator.start();self._persist()
        self.poll()

    def pause(self):
        with self.lock:
            if not self.coordinator:raise RuntimeError('camera-program load FILE first')
            self.coordinator.pause();self._motion_sync();self._persist()
    def resume(self):
        with self.lock:
            if not self.coordinator:raise RuntimeError('camera-program load FILE first')
            self.coordinator.resume();self._motion_sync();self._persist()
    def stop(self,reason='operator_stop'):
        with self.lock:
            if not self.coordinator:return
            if self.coordinator.snapshot().state not in (State.LOADED,State.ACTIVE,State.PAUSED,State.TRANSITIONING):return
            request=self.coordinator.stop(reason)
            if request:self.request=request
            self._motion_sync();self._persist()
        self.poll()

    def trigger(self,name):
        with self.lock:
            if not self.coordinator:raise RuntimeError('no canonical execution')
            snap=self.coordinator.snapshot();self.occurrence_serial+=1
            occurrence=TriggerOccurrence(str(self.occurrence_serial),snap.execution_id or 'not-started',
                snap.phase_generation,name,'manual',self.clock(),snap.phase_id or 'not-entered')
            result=self.coordinator.submit_trigger(occurrence);self._persist()
            return result

    def motion_status(self):
        worker=getattr(self.session,'motion',None)
        return json_value(worker.status()) if worker else {'configured':False}

    def _motion_required(self,phase_id):
        phase=next((p for p in self.plan.phases if p.id==phase_id),None)
        ids={t.when['trigger'] for t in phase.transitions if 'trigger' in t.when} if phase else set()
        return any(t.id in ids and t.source=='motion' for t in self.plan.triggers)

    def _motion_sync(self):
        worker=getattr(self.session,'motion',None)
        if not worker:return
        snap=self.coordinator.snapshot()
        if snap.state!=State.ACTIVE or self.session.controlled_stop or self.session.readiness.summary()['state']!='READY':
            worker.disarm();return
        phase=next(p for p in self.plan.phases if p.id==snap.phase_id)
        ids={t.when['trigger'] for t in phase.transitions if 'trigger' in t.when}
        triggers=[t for t in self.plan.triggers if t.id in ids and t.source=='motion']
        worker.arm((snap.execution_id,snap.phase_id,snap.phase_generation,self.session.owner_generation),triggers)

    def submit_motion(self,onset):
        # Owner/event pump only. No image processing, no phase jump.
        with self.lock:
            s=self.coordinator.snapshot();self.occurrence_serial+=1
            execution,phase,generation,owner_generation=onset.binding
            occurrence=TriggerOccurrence('motion-'+str(self.occurrence_serial),execution,generation,
                onset.trigger_id,'motion',self.clock(),phase,
                observed_monotonic_ns=onset.observation_ns,source_detail=onset.evidence)
            if owner_generation!=self.session.owner_generation or onset.arm_id!=self.session.motion.producer.arm_id:
                reason='stale_motion_arm_or_source_generation'
                self.session.event('motion_rejected',reason=reason,evidence=json_value(onset));return InputDecision(False,reason)
            decision=self.coordinator.submit_trigger(occurrence)
            self.session.event('motion_occurrence',accepted=decision.accepted,reason=decision.reason,evidence=json_value(occurrence))
            return decision

    def _motion_poll(self):
        worker=getattr(self.session,'motion',None)
        if not worker:return
        for onset in worker.drain():self.submit_motion(onset)
        self._motion_sync()
        if worker.error and self._motion_required(self.coordinator.snapshot().phase_id):self.fail('motion detector unavailable: '+worker.error)

    def fail(self,reason):
        with self.lock:
            if threading.current_thread() is self.session.engine.thread:
                self.pending_failure=str(reason);return
            if self.coordinator and self.coordinator.snapshot().state in LIVE:
                self.coordinator.fail_application(str(reason)[:4096]);self._motion_sync();self._persist()

    def _valid_gate(self,request=None):
        snap=self.coordinator.snapshot()
        phase_id=request.target_phase_id if request and request.intent=='enter' else snap.phase_id
        worker=getattr(self.session,'motion',None)
        if worker and worker.error and self._motion_required(phase_id):
            raise RuntimeError('required motion detector unavailable before saving gate: '+worker.error)
        if self.pending_failure:return False
        if snap.state not in (State.ACTIVE,State.PAUSED,State.TRANSITIONING):return False
        if request is not None:
            op=snap.active_operation
            return bool(op and op.operation_id==request.operation_id and
                snap.execution_id==request.execution_id and snap.phase_generation==request.phase_generation and
                (request.target_capture if request.intent=='enter' else snap.capture))
        return snap.state in (State.ACTIVE,State.PAUSED) and snap.capture

    def _context(self,request,reason):
        snap=self.coordinator.snapshot()
        entry=request.intent=='enter'
        data=json_value(request)
        data.update(program_id=self.plan.id,profile=self.plan.profile,
                    source_sha256=self.plan.source_sha256,normalized_sha256=self.plan.normalized_sha256,
                    phase_id=request.target_phase_id if entry else snap.phase_id,
                    phase_generation=request.phase_generation+1 if entry else snap.phase_generation,
                    entry_operation_id=request.operation_id if entry else (self.entry_context or {}).get('entry_operation_id'),
                    motion_resources={k:dict(config=v.record(),config_sha256=v.sha256) for k,v in getattr(self.session.args,'motion_resources',{}).items()},
                    clip_start_reason=reason,entry_event_origins=json_value(next(p.entry_origins for p in self.plan.phases if p.id==request.target_phase_id)) if entry else (self.entry_context or {}).get('entry_event_origins',[]))
        return data

    def open_gate(self,name,request=None):
        """Atomic stop/failure fence check + gate open, on engine worker only."""
        with self.lock:
            if not self._valid_gate(request):return False
            self._healthy();self.session.readiness.require_ready()
            if request:
                context=self._context(request,'phase_entry' if request.intent=='enter' else 'phase_event')
            else:
                context=dict(self.entry_context or {});context['clip_start_reason']='manual_transition'
            context.update(gate_open_monotonic_ns=self.clock(),requested_fps=self.session.args.fps,
                verified_fps=self.session.summary.get('observed',{}).get('stream',{}).get('fps'))
            self.session.gate.camera_program_context=context
            self.session.gate.start(name)
            if request and request.intent=='enter':self.entry_context=context
            return True

    def _finish_clip(self):
        s=self.session
        result=s.gate.stop() if s.gate.state in ('ARMING','RECORDING','FINALIZING') else None
        if result and result['session_status'] not in ('completed',WARNINGS):
            raise RuntimeError('canonical phase finalization failed: '+str(result.get('error') or result['session_status']))
        self._healthy()
        return result

    def _wait_recording(self,request):
        deadline=time.monotonic()+15
        while self.session.gate.state=='ARMING':
            with self.lock:
                if not self._valid_gate(request):return
            if time.monotonic()>=deadline:raise TimeoutError('canonical record keyframe startup timeout')
            self.session.wait(.02,'camera-program-arming')
        if self.session.gate.state!='RECORDING':raise RuntimeError('canonical recording child startup failed')

    def _effect(self,request,info):
        with self.lock:
            fenced=self.pending_failure or self.coordinator.snapshot().state in (State.STOPPING,State.FAILED)
            if fenced and request.intent!='stop':
                return dict(warnings=(),state=self.session.current_state(),gate_state=self.session.gate.state,
                            completed_monotonic_ns=self.clock())
        self._healthy();warnings=[]
        with self.session.gate.lock:
            if self.session.gate.active and self.session.gate.active[1].get('camera_program'):
                context=self.session.gate.active[1]['camera_program']
                key='latest_setting_request' if request.intent=='settings' else 'exit_request'
                context[key]=json_value(request)
        if request.intent=='settings':
            result=self.session.apply_transition(runtime_values(request.settings),info)
        else:
            result=self._finish_clip()
            if request.intent=='enter':
                values=runtime_values(request.settings)
                if values:self.session.apply_transition(values,info)
                self.session.wait_ready(15)
                self._verify(request.settings)
                if request.target_capture:
                    if self.open_gate(self.session.next_clip_name(),request):self._wait_recording(request)
        if result and result.get('session_status')==WARNINGS:warnings.append('previous clip completed with integrity warnings')
        self._healthy();self._verify(request.settings if request.intent in ('enter','settings') else {})
        if request.intent=='settings' and self.session.gate.state=='ARMING':self._wait_recording(request)
        return dict(warnings=tuple(warnings),state=self.session.current_state(),
                    gate_state=self.session.gate.state,completed_monotonic_ns=self.clock())

    def _verify(self,settings):
        self._healthy()
        current=self.session.current_state()
        for key,value in runtime_values(settings).items():
            if current[key]!=value:raise RuntimeError('requested canonical state not applied: '+key)
        self.session.readiness.require_ready()

    def poll(self):
        # Mode-change waits re-enter Session.wait on the SAME engine worker: do not
        # run coordinator or dispatch a second mutation from that worker.
        if threading.current_thread() is self.session.engine.thread or self.closed:return
        with self.lock:
            if not self.coordinator:return
            if self.pending_failure:
                reason=self.pending_failure;self.pending_failure=None;self.fail(reason)
            if self.coordinator.snapshot().state in LIVE:
                try:
                    if not self.session.controlled_stop:self._healthy()
                    new=self.session.gate.records[self.record_cursor:]
                    if any(r['session_status']=='failed' for r in new):raise RuntimeError('program-owned clip failed')
                    self.record_cursor=len(self.session.gate.records)
                except Exception as exc:self.fail(exc)
            if self.future is not None and self.future.done() and self.request is None:
                with self.session.engine.cv:
                    if self.session.engine.active:return
                try:self.future.result()
                except Exception as exc:self.cleanup_error=str(exc)
                self.future=None;self.cleanup_done=True
            if self.future is not None and self.future.done():
                with self.session.engine.cv:
                    if self.session.engine.active:return
                try:
                    outcome=self.future.result()
                    receipt=ApplyReceipt(self.request.operation_id,self.request.execution_id,self.request.phase_generation,
                        True,outcome['completed_monotonic_ns'],warnings=outcome['warnings'],
                        provenance=receipt_value({'state':outcome['state'],'gate_state':outcome['gate_state']}))
                except Exception as exc:
                    receipt=ApplyReceipt(self.request.operation_id,self.request.execution_id,self.request.phase_generation,
                        False,self.clock(),error=str(exc)[:4096])
                with self.session.gate.lock:
                    if self.session.gate.active and self.session.gate.active[1].get('camera_program'):
                        self.session.gate.active[1]['camera_program']['latest_apply_receipt']=json_value(receipt)
                self.future=None;self.request=None
                result=self.coordinator.submit_receipt(receipt)
                if isinstance(result,ApplyRequest):self.request=result
                elif not result.accepted and self.coordinator.snapshot().state in LIVE:
                    self.fail('adapter receipt rejected: '+result.reason)
                self._persist()
            self._motion_poll()
            request=self.coordinator.advance()
            self._motion_sync()
            if request:self.request=request
            if self.coordinator.snapshot().state==State.FAILED:
                if self.future is None and not self.cleanup_done:
                    with self.session.engine.cv:
                        if self.session.engine.active or self.session.engine.pending:return
                    if self.request is not None:
                        req=self.request
                        self.coordinator.submit_receipt(ApplyReceipt(req.operation_id,req.execution_id,req.phase_generation,
                            False,self.clock(),error='cancelled before application apply'))
                    self.future=self.session.engine.barrier(self._failure_cleanup,provenance={'camera_program':{'cleanup':True}})
                    self.request=None
                self._persist();return
            if self.request is not None and self.future is None:
                with self.session.engine.cv:
                    if self.session.engine.active or self.session.engine.pending:return
                    req=self.request;data={'camera_program':json_value(req)}
                    # Canonical settings use the same TransitionEngine.apply path;
                    # exclusive admission prevents an early coalesced future "success".
                    self.future=self.session.engine.barrier(lambda info:self._effect(req,info),provenance=data)
            self._persist()

    def _failure_cleanup(self,info):
        try:
            if self.session.gate.state in ('ARMING','RECORDING','FINALIZING'):self.session.gate.stop()
        except Exception as exc:self.cleanup_error=str(exc)
        return dict(warnings=(),state=self.session.current_state(),gate_state=self.session.gate.state,completed_monotonic_ns=self.clock())

    def _persist(self):
        if not self.coordinator:return
        snap=self.coordinator.snapshot()
        for row in snap.provenance:
            if row.serial>self.last_serial:
                try:self.session.event('camera_program',provenance=json_value(row))
                except Exception as exc:
                    errors=self.session.summary.setdefault('camera_program_log_errors',[])
                    if len(errors)<8:errors.append(str(exc))
        self.last_serial=max(self.last_serial,max((r.serial for r in snap.provenance),default=0))
        # Keep full detailed records in event log, not repeated whole-ring snapshots.
        status=json_value(snap);status.pop('provenance',None)
        status.update(profile=self.plan.profile,capture_domain=self.plan.capture_domain,
                      adapter_cleanup_done=self.cleanup_done,adapter_cleanup_error=self.cleanup_error,motion=self.motion_status())
        self.session.summary['camera_program']=status
        # Attach acknowledgement evidence to a still-open clip, before final JSON commit.
        with self.session.gate.lock:
            if self.session.gate.active and self.session.gate.active[1].get('camera_program'):
                context=self.session.gate.active[1]['camera_program']
                if snap.state in (State.ACTIVE,State.PAUSED) and context.get('phase_generation')==snap.phase_generation:
                    context.setdefault('entry_receipt_ack_monotonic_ns',self.clock())
                    context['last_coordinator_snapshot']=status

    def status(self):
        with self.lock:
            self._persist()
            return self.session.summary.get('camera_program',{'state':'UNLOADED'})

    def stop_and_wait(self,reason='operator_stop'):
        count=len(self.session.gate.records)
        self.stop(reason)
        deadline=time.monotonic()+self.timeout_ns/1e9+30
        while self.future is not None or self.coordinator.snapshot().state in LIVE:
            self.poll()
            if time.monotonic()>deadline:raise TimeoutError('canonical stop timeout')
            time.sleep(.01)
        return self.session.gate.records[-1] if len(self.session.gate.records)>count else None

    def close(self):
        if self.closed:return
        self.stop('session_close')
        self.poll()
        deadline=time.monotonic()+self.timeout_ns/1e9+30
        while self.coordinator and (self.future is not None or self.coordinator.snapshot().state in LIVE):
            self.poll()
            if time.monotonic()>deadline:
                self.fail('adapter close timeout');raise TimeoutError('canonical adapter cleanup deadline exceeded')
            time.sleep(.01)
        self._persist();self.closed=True
