"""Canonical timelapse binding; called ONLY by the existing capture-loop owner.

No camera acquisition, worker or independent scheduler. Producer ingress uses the
existing terminal queue. Qualified motion uses an independent shared core.
"""
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from decimal import Decimal
from enum import Enum
from fractions import Fraction
import math
import uuid
from capture_common.program import compile_program, load_program
from capture_common.program.coordinator import Coordinator
from capture_common.program.runtime_model import ApplyReceipt, ApplyRequest, State, TriggerOccurrence, InputDecision

TERMINAL = frozenset((State.STOPPED, State.COMPLETED, State.FAILED))
_CURRENT = object()
CONFLICTS = frozenset(('interval', 'pause', 'resume', 'capture', 'motion', 'motion_off'))


def json_value(v):
    if isinstance(v, Fraction):return {'numerator':v.numerator, 'denominator':v.denominator}
    if isinstance(v, Decimal):return str(v)
    if isinstance(v, Enum):return v.value
    if is_dataclass(v):return {f.name:json_value(getattr(v,f.name)) for f in fields(v)}
    if isinstance(v, Mapping):return {k:json_value(x) for k,x in v.items()}
    if isinstance(v, (tuple,list)):return [json_value(x) for x in v]
    return v


def cadence(value):
    # One explicit conversion at Scheduler's existing Decimal grid boundary.
    return Decimal(value.numerator) / Decimal(value.denominator)


from camera_shared.motion import MotionProducer, load_resources, validate_trigger


class TimelapseProfile:
    id='timelapse.v1';version=1;capture_domain='timelapse'
    supported_fields=frozenset(('interval_s',))
    def __init__(self,resources=None):self.resources=resources or {}

    def normalize_settings(self, settings, *, path):
        if set(settings)-self.supported_fields:raise ValueError('unsupported timelapse field')
        for v in settings.values():
            if not isinstance(v,Fraction) or v<=0:raise ValueError('interval_s must be a positive exact number')
            try:valid=math.isfinite(float(v)) and float(v)>0
            except OverflowError:valid=False
            if not valid:raise ValueError('interval_s outside application numeric range')
        return dict(settings)
    normalize_patch=normalize_settings

    def validate_state(self, settings, *, capture, path):
        self.normalize_settings(settings,path=path)
        if capture and 'interval_s' not in settings:raise ValueError('capture phase requires interval_s')

    def validate_ramp(self, parameter, *, path):
        raise ValueError('timelapse interval ramps unsupported')

    def normalize_trigger(self, trigger, *, path):
        if trigger.source=='motion' and not self.resources:raise ValueError('MOTION TRIGGER PRODUCER DEFERRED: configure detector resources first')
        return validate_trigger(trigger,self.resources)


class TimelapseProgramAdapter:
    """Synchronous safe-point adapter. begin/finish remain Scheduler-owned.

    start/stop/trigger only request common work. poll applies it when there is no
    protected attempt. Public methods are owner-loop methods, not thread ingress.
    """
    def __init__(self,machine,settings,storage,clock,*,healthy=lambda:True,
                 id_factory=lambda:uuid.uuid4().hex,monotonic_ns=None,stop_requested=lambda:False):
        self.machine=machine;self.settings=settings;self.storage=storage;self.clock=clock
        self.healthy=healthy;self.id_factory=id_factory;self.stop_requested=stop_requested
        self.ns=monotonic_ns or (lambda:int(clock.counter()*1_000_000_000))
        self.plan=None;self.coordinator=None;self.closed=False;self.last_serial=0
        self.occurrence_serial=0;self.entry_request=None;self.latest_request=None
        self.grid_origin=None;self.cleanup_error=None;self.logging_error=None
        self.last_receipt=None;self.entry_receipt=None
        self.motion=MotionProducer({});self.motion_serial=0;self.motion_source_generation=0;self.motion_last_decision=None

    @property
    def owns_capture(self):
        # Ownership stays reserved even after completion/failure: no hidden legacy
        # resume can turn saving back on. Explicit fresh load/start is required.
        return self.coordinator is not None

    def _preflight(self):
        m=self.machine
        if self.settings['schedule'] is not None:raise ValueError('legacy schedule and camera-program are mutually exclusive')
        if m.motion is not None or m.burst or self.settings['detection']['enabled'] and not self.settings['detection']['disabled']:
            raise ValueError('legacy motion saving cannot share canonical ownership')
        if m.manual or m.pauses-{'program'}:raise ValueError('pending/manual capture or pause conflicts with canonical start')
        if m.stopped or not self.healthy():raise ValueError('application source is not healthy')

    def load(self,path):
        if self.closed:raise ValueError('adapter closed')
        if self.coordinator and self.coordinator.snapshot().state not in (State.LOADED,State.STOPPED,State.COMPLETED):
            raise ValueError('stop active program before loading; failed execution requires a fresh application')
        self._preflight()
        if self.motion.resources:
            import cv2, numpy
        if self.machine.attempt is not None:raise ValueError('protected cycle busy')
        # Parse/preflight fail without touching existing grid/plan.
        profile=TimelapseProfile(self.motion.resources)
        plan=compile_program(load_program(path),profiles={profile.id:profile})
        self.plan=plan
        self.coordinator=Coordinator(plan,clock=self.ns,id_factory=self.id_factory)
        self.last_serial=0;self.entry_request=None;self.latest_request=None;self.last_receipt=None;self.entry_receipt=None
        self._disable();self._persist()
        return self.status()

    def detectors(self,path):
        if self.coordinator:raise ValueError('configure detectors before loading camera-program; fresh application required to change resources')
        resources=load_resources(path)
        geometry=self.settings['camera']['settings']['resolution']
        for config in resources.values():config.validate_geometry(geometry['width'],geometry['height'])
        self.motion=MotionProducer(resources)

    def _motion_sync(self):
        if not self.coordinator:return
        s=self.coordinator.snapshot()
        if s.state!=State.ACTIVE:self.motion.disarm();return
        phase=next(p for p in self.plan.phases if p.id==s.phase_id)
        ids={t.when['trigger'] for t in phase.transitions if 'trigger' in t.when}
        triggers=[t for t in self.plan.triggers if t.id in ids and t.source=='motion']
        self.motion.arm((s.execution_id,s.phase_id,s.phase_generation,self.motion_source_generation),triggers)

    def reset_motion(self):
        self.motion_source_generation+=1;self.motion.disarm();self._motion_sync()

    def motion_due(self):
        self._motion_sync();return self.motion.due(self.ns())

    def observe_motion(self,raw,frame_id,observed_ns):
        try:
            for onset in self.motion.observe(raw,frame_id,observed_ns):self.submit_motion(onset)
        except Exception as exc:self.fail('motion detector unavailable: '+str(exc))

    def submit_motion(self,onset):
        c=self._require();self.motion_serial+=1
        execution,phase,generation,source_generation=onset.binding
        if source_generation!=self.motion_source_generation or onset.arm_id!=self.motion.arm_id:
            self.motion_last_decision='stale_motion_arm_or_source_generation';return InputDecision(False,self.motion_last_decision)
        occurrence=TriggerOccurrence('motion-'+str(self.motion_serial),execution,generation,
            onset.trigger_id,'motion',self.ns(),phase,observed_monotonic_ns=onset.observation_ns,source_detail=onset.evidence)
        decision=c.submit_trigger(occurrence);self.motion_last_decision=decision.reason
        self._log();return decision

    def start(self):
        if not self.coordinator:raise ValueError('load a camera-program first')
        self._preflight()
        self.coordinator.start()

    def pause(self):
        if self.machine.attempt is not None:raise ValueError('protected cycle busy')
        self._require().pause();self._motion_sync();self._persist()

    def resume(self):
        self._require().resume();self._motion_sync();self._persist()

    def _require(self):
        if not self.coordinator:raise ValueError('no camera-program loaded')
        return self.coordinator

    def stop(self,reason='operator_stop'):
        c=self._require()
        if c.snapshot().state not in TERMINAL|{State.STOPPING}:c.stop(reason)
        self._motion_sync()

    def trigger(self,name,*,context=_CURRENT,received_ns=None):
        c=self._require();s=c.snapshot();self.occurrence_serial+=1
        if context is _CURRENT:context=(s.execution_id,s.phase_id,s.phase_generation,s.state.value)
        if context is None:raise ValueError('trigger received without an active program context')
        execution,phase,generation,received_state=context
        if received_state!=State.ACTIVE.value:raise ValueError('trigger received while program was not ACTIVE')
        occurrence=TriggerOccurrence(str(self.occurrence_serial),execution,generation,
                                     name,'manual',self.ns() if received_ns is None else received_ns,phase)
        decision=c.submit_trigger(occurrence)
        self._log()
        if not decision.accepted:raise ValueError('trigger rejected: '+decision.reason)
        return decision

    def fail(self,reason):
        c=self.coordinator
        if c and c.snapshot().state not in TERMINAL:
            if c.snapshot().state==State.LOADED:c.stop('application_failure')
            c.fail_application(str(reason)[:4096] or 'application_failure')
        if self.machine.attempt is None:self._disable()
        self.motion.disarm();self._log()

    def _disable(self):
        m=self.machine
        if m.attempt is not None:raise RuntimeError('cannot close gate during protected cycle')
        # Retire, rather than skip, old slots. No idle debt or grid advancement.
        m.normal=None;m.normal_allowed=False;m.manual.clear();m.late=0
        self.grid_origin=None

    def _apply_interval(self,value):
        m=self.machine;now=self.clock.now()
        m.queue(max(m.time,Decimal(str(now))),'interval',value=cadence(value),source='camera-program')
        m.advance(now)
        if m.current!=cadence(value):raise RuntimeError('interval apply not accepted')
        self.grid_origin=m.normal.origin

    def _observe_stop(self):
        if self.stop_requested() and self.coordinator.snapshot().state not in TERMINAL|{State.STOPPING}:
            self.stop('application_close')

    def _valid_gate(self,r):
        self._observe_stop()
        s=self.coordinator.snapshot()
        return (s.state not in TERMINAL|{State.STOPPING} and
                s.active_operation==r and s.execution_id==r.execution_id and
                s.phase_generation==r.phase_generation and not self.machine.stopped and self.healthy())

    def _apply(self,r):
        self.latest_request=r
        if r.intent in ('stop','complete'):
            self._disable();return
        if r.intent=='enter':self._disable()
        self._observe_stop()
        # A pre-existing stop fence avoids unstarted target setting mutation.
        if self.coordinator.snapshot().state==State.STOPPING:return
        if not self.healthy() or self.machine.stopped:raise RuntimeError('source unhealthy before apply')
        if 'interval_s' in r.settings:
            self._apply_interval(r.settings['interval_s'])
        self._observe_stop()
        if r.intent=='enter':
            # A noncapture phase may apply cadence but cannot retain its grid.
            if not r.target_capture:self._disable()
            elif not self._valid_gate(r):
                self._disable()
                if self.coordinator.snapshot().state!=State.STOPPING:raise RuntimeError('saving gate fenced')
            else:
                # Existing interval apply establishes an immediate fresh grid.
                # Recheck follows setting apply, just before saving is enabled.
                self.machine.normal_allowed=True
                self.entry_request=r
        elif r.intent=='settings':
            if not self.coordinator.snapshot().capture:self._disable()
            elif not self._valid_gate(r):
                self._disable()
                if self.coordinator.snapshot().state!=State.STOPPING:raise RuntimeError('saving gate fenced')

    def poll(self):
        if not self.coordinator or self.closed:return
        c=self.coordinator
        # Do not submit state patches while a protected image is busy. At its
        # safe end, common chooses due exit before any still-unsubmitted events.
        # Operator stop/failure can fence independently while the cycle finishes.
        if self.machine.attempt is not None:return
        self._observe_stop()
        c.advance()
        self._motion_sync()
        if c.snapshot().state==State.FAILED:
            self._disable()
            pending=c.snapshot().active_operation
            if pending:
                c.submit_receipt(ApplyReceipt(pending.operation_id,pending.execution_id,
                    pending.phase_generation,False,self.ns(),error='cancelled_after_application_failure'))
            try:self._persist()
            except Exception as exc:self.cleanup_error=str(exc)[:1024]
            return
        r=c.snapshot().active_operation
        if r is None:
            self._log();return
        error=None
        try:
            self.machine.pauses.add('program_apply')
            try:self._apply(r)
            finally:self.machine.pauses.discard('program_apply')
            self._persist()  # metadata failure is an application apply failure
        except Exception as exc:
            error=str(exc)[:4096] or 'application apply failed'
            self._disable()
        receipt=ApplyReceipt(r.operation_id,r.execution_id,r.phase_generation,error is None,self.ns(),
                             error=error,provenance={'grid_origin_s':None if self.grid_origin is None else Fraction(self.grid_origin),
                                                   'saving_enabled':self.machine.normal_allowed,
                                                   'interval_s':None if self.machine.current is None else Fraction(self.machine.current)})
        self.last_receipt=receipt
        decision=c.submit_receipt(receipt)  # STOPPING may emit cleanup; next safe poll applies it.
        if not isinstance(decision,ApplyRequest) and not decision.accepted:
            self.fail('adapter receipt rejected: '+decision.reason)
        if r.intent=='enter' and c.snapshot().state==State.ACTIVE:self.entry_receipt=receipt
        self._motion_sync()
        if c.snapshot().state==State.FAILED:self._disable()
        try:self._persist()
        except Exception as exc:self.fail('program metadata write failed: '+str(exc))

    def image_context(self):
        if not self.coordinator:return None
        s=self.coordinator.snapshot()
        return dict(program_id=s.program_id,profile=self.plan.profile,
                    source_sha256=self.plan.source_sha256,normalized_sha256=self.plan.normalized_sha256,
                    execution_id=s.execution_id,phase_id=s.phase_id,phase_generation=s.phase_generation,
                    capture=s.capture,interval_s=str(self.machine.current),grid_origin_s=json_value(self.grid_origin),
                    cycle=self.machine.cycle,number=self.machine.number,
                    entry_request=json_value(self.entry_request),latest_request=json_value(self.latest_request),
                    entry_receipt=json_value(self.entry_receipt),latest_receipt=json_value(self.last_receipt),program_elapsed_s=json_value(s.program_elapsed_s),
                    phase_elapsed_s=json_value(s.phase_elapsed_s),motion_resources={k:dict(config=v.record(),config_sha256=v.sha256) for k,v in self.motion.resources.items()})

    def ingress_context(self):
        if not self.coordinator:return None
        s=self.coordinator.snapshot()
        return (s.execution_id,s.phase_id,s.phase_generation,s.state.value)

    def status(self):
        if not self.coordinator:return {'state':'UNLOADED'}
        s=self.coordinator.snapshot()
        result={k:json_value(getattr(s,k)) for k in ('state','program_id','source_sha256','normalized_sha256',
                'execution_id','phase_id','phase_generation','capture','program_elapsed_s','phase_elapsed_s',
                'active_operation','stop_reason','failure_reason','completion_reason','pending_occurrences')}
        result.update(profile=self.plan.profile,grid_origin_s=json_value(self.grid_origin),
                      interval_s=str(self.machine.current),saving_enabled=self.machine.normal_allowed,
                      receipt=json_value(self.last_receipt),logging_error=self.logging_error,cleanup_error=self.cleanup_error,
                      motion=json_value(self.motion.last),motion_decision=self.motion_last_decision,
                      motion_resources={k:dict(config=v.record(),config_sha256=v.sha256) for k,v in self.motion.resources.items()})
        return result

    def _log(self):
        if not self.coordinator:return
        for item in self.coordinator.snapshot().provenance:
            if item.serial<=self.last_serial:continue
            self.last_serial=item.serial
            try:self.storage.event(self.clock.now(),'camera_program',json_value(item),self.machine.cycle,source='camera-program')
            except Exception as exc:self.logging_error=str(exc)[:1024]

    def _persist(self):
        self._log()
        self.storage.document['session']['camera_program']=self.status()
        self.storage._json()

    def close(self,reason='application_close'):
        if self.closed:return
        if self.machine.attempt is not None:raise RuntimeError('finish protected cycle before program close')
        try:
            if self.coordinator:
                self.stop(reason)
                # One outstanding apply plus cleanup, no background wait.
                for _ in range(2):self.poll()
        finally:
            if self.coordinator:self._disable()
            self.closed=True
