"""Deterministic, I/O-free scheduling state machine. Times are session seconds.

begin()/finish() bracket one protected cycle. finish time includes logs/output.
No method sleeps, changes wall time or touches a camera.
"""
from dataclasses import dataclass
from decimal import Decimal, ROUND_FLOOR, ROUND_CEILING
import heapq
from capture_common.values import seconds as D


@dataclass
class Grid:
    origin: Decimal
    interval: Decimal
    index: int = 0
    trigger: str = "interval"

    @property
    def due(self):
        return self.origin + self.index * self.interval

    def future(self, now, *, include_equal=True):
        if self.due > now or (not include_equal and self.due == now):
            return 0
        delta = (now - self.origin) / self.interval
        target = (int(delta.to_integral_value(rounding=ROUND_FLOOR)) + 1 if include_equal
                  else int(delta.to_integral_value(rounding=ROUND_CEILING)))
        skipped = max(0, target - self.index)
        self.index = target
        return skipped


@dataclass
class Attempt:
    cycle: int
    number: int
    start: Decimal
    scheduled: Decimal | None
    trigger: str
    grid: Grid | None
    timing_id: int


class FailureCounter:
    """A unique attempt is counted once, even if several consumers report it."""
    def __init__(self, limit=3):
        self.limit = limit
        self.count = 0
        self.last_attempt_id = -1

    def failed(self, attempt_id):
        if type(attempt_id) is not int or attempt_id < 0:
            raise ValueError("Acquisition attempt IDs must be non-negative monotonic integers")
        if attempt_id > self.last_attempt_id:
            self.last_attempt_id = attempt_id
            self.count += 1
        return self.count >= self.limit

    def fresh_frame(self):
        self.count = 0
        # Keep the high-water mark: late reports cannot count again; bounded memory.


class Scheduler:
    """One session clock, a persistent normal grid and a temporary motion grid.

    Pauses mask saving only. Detection and all timers continue, except detection
    is suspended during explicit settle. No obsolete grid is caught up on return.
    """
    def __init__(self, interval=2, *, mode="adaptive", adaptive_limit=3,
                 first_number=1, digits=4, duration=None, max_frames=None,
                 camera_failure_limit=3):
        if mode not in ('adaptive','strict'):raise ValueError('Unknown timing mode')
        self.current=None if interval is None else D(interval,zero=False)
        self.normal=Grid(D(0),self.current) if self.current is not None else None
        self.normal_allowed=self.normal is not None
        self.motion_grid=None; self.motion=None; self.active_rule=None
        self.burst=False; self.hold_until=None
        self.mode=mode; self.adaptive_limit=adaptive_limit
        self.duration=None if duration is None else D(duration,zero=False)
        self.max_frames=max_frames; self.number=first_number; self.maximum=10**digits-1
        self.cycle=self.saved=self.failed=self.dropped=self.completed_cycle=0
        self.timing_id=1 if self.normal else 0
        self.normal_tid=self.timing_id; self.motion_tid=0
        self.time=D(0); self.late=0; self.pauses=set(); self.attempt=None; self.stopped=None
        self.events=[]; self._queue=[]; self._serial=0; self._rule_id=0
        self.program_row=0 # no schedule: the entire session is one program
        self.manual=[]; self.runtime_settle=True
        self.failures=FailureCounter(camera_failure_limit)
        self.capture_window=None # production/simulation bind the explicit admission policy

    @property
    def grid(self):
        return self.motion_grid if self.burst else self.normal if self.normal_allowed else None

    @property
    def effective_interval(self):
        return None if self.grid is None else self.grid.interval

    @property
    def capture_due(self):
        return self.manual[0] if self.manual else None

    def record(self,kind,**data):
        self.events.append(dict(time_s=self.time,kind=kind,**data))

    def queue(self,at,action,**data):
        at=D(at)
        if at<self.time:raise ValueError('Cannot queue an event in the past')
        source=data.pop('source','schedule' if action.startswith('schedule_') else 'live')
        if action.startswith('schedule_'):action=action[9:]
        if action=='stop':action='pause'
        priority=0 if action=='quit' else 1 if action=='motion_end' else (2 if action=='interval' else 3) if source=='schedule' else 5 if action=='detection' else 4
        self._serial+=1
        heapq.heappush(self._queue,(at,priority,self._serial,action,dict(data,source=source)))

    def add_schedule(self,events):
        for i,e in enumerate(events):
            action=e['action'];data={}
            if action=='motion':
                action='motion_start'
                data=dict(interval=e['value'],hold=e.get('hold_s',0),return_mode=e.get('return'),rule_id=f'schedule-{i}',end=e.get('end_s'))
                if e.get('end_s') is not None:self.queue(e['end_s'],'motion_end',rule_id=f'schedule-{i}',source='schedule')
            elif action in ('interval','runtime_settle'):data['value']=e['value']
            self.queue(e['time_s'],action,source='schedule',program_row=i+1,**data)

    def _limit(self,now):
        if self.duration is not None and now>=self.duration:
            # A blocking protected cycle can span the rest of a finite run.
            # Account only still-unfulfilled targets strictly before its end.
            grid=self.grid
            if (not self.stopped and self.capture_window is not None and grid is not None and not self.pauses
                    and not (self.max_frames is not None and self.saved>=self.max_frames) and self.number<=self.maximum):
                exclusive=int(((self.duration-grid.origin)/grid.interval).to_integral_value(rounding=ROUND_CEILING))
                count=max(0,exclusive-grid.index)
                if count:
                    first=grid.index;target=grid.due;grid.index+=count;self.time=now
                    self._drop(count,'duration_elapsed_unfulfilled',classification='MISSED',
                               grid_origin_s=grid.origin,interval_s=grid.interval,first_grid_index=first,
                               first_target_s=target,last_target_s=target+(count-1)*grid.interval,
                               duration_s=self.duration,continued=False)
            self.stopped=self.stopped or 'duration'
        if self.max_frames is not None and self.saved>=self.max_frames:self.stopped=self.stopped or 'max_frames'
        if self.number>self.maximum:self.stopped=self.stopped or 'number_limit'

    def _expire(self,at,inclusive=True):
        if self.burst and self.hold_until is not None and (self.hold_until<at or inclusive and self.hold_until==at):
            self.time=self.hold_until
            self._return()

    def _skip_masked(self,now):
        if self.normal and (self.pauses or self.burst or not self.normal_allowed):self.normal.future(now,include_equal=False)
        if self.motion_grid and self.pauses:self.motion_grid.future(now,include_equal=False)

    def advance(self,at):
        if self.attempt is not None:raise RuntimeError('Finish the protected cycle first')
        now=D(at)
        if now<self.time:raise ValueError('Session clock must not move backwards')
        self._limit(now)
        if self.stopped:self.time=now;return
        while self._queue and self._queue[0][0]<=now:
            when=self._queue[0][0]
            self._expire(when,inclusive=False)
            self._skip_masked(when)
            self.time=when
            # A detection at the exact expiry may refresh hold before expiry.
            while self._queue and self._queue[0][0]==when:
                _,_,_,action,data=heapq.heappop(self._queue)
                try:self._apply(action,when,data)
                except ValueError as exc:self.record('event_rejected',source=data['source'],action=action,result=str(exc))
                if self.stopped:break
            if self.stopped:break
            self._expire(when)
        if not self.stopped:self._expire(now)
        self._skip_masked(now)
        self.time=now

    def _apply(self,action,when,data):
        source=data.get('source','live');old=None
        if action=='interval':
            old=self.current;self.current=D(data['value'],zero=False)
            self.normal=Grid(when,self.current)
            self.timing_id+=1;self.normal_tid=self.timing_id
            self.normal_allowed=True
            self.late=0
        elif action=='capture':self.manual.append(when)
        elif action in ('pause','settle_start'):
            self.pauses.add('settle' if action=='settle_start' else 'schedule' if source=='schedule' else 'manual')
            self.late=0
        elif action in ('resume','settle_end'):
            self.pauses.discard('settle' if action=='settle_end' else 'schedule' if source=='schedule' else 'manual')
        elif action in ('motion_start','base_motion'):
            ret=data.get('return_mode')
            if ret=='previous' and self.current is None:raise ValueError('return=previous requires a normal interval')
            self._rule_id+=1
            self.motion=dict(id=data.get('rule_id',f'live-{self._rule_id}'),interval=D(data['interval'],zero=False),
                             hold=D(data.get('hold',0)),return_mode=ret,end=data.get('end'),start=when)
            self.record('reference_reset',source=source)
        elif action in ('motion_end','motion_off'):
            if self.motion is None or data.get('rule_id',self.motion['id'])!=self.motion['id']:return
            ended=self.motion
            self.motion=None
            if self.burst and self.active_rule['hold']==0:self._return()
            elif not self.burst and ended['return_mode']=='none':self.normal_allowed=False
            self.record('reference_reset',source=source)
        elif action=='detection':
            if self.motion is None or 'settle' in self.pauses:return
            if data.get('rule_id',self.motion['id'])!=self.motion['id']:return
            observed=D(data.get('received_s',when))
            if observed<self.motion['start'] or self.motion['end'] is not None and observed>=D(self.motion['end']):return
            result=data['result']
            if result=='not_evaluated':return
            if result=='no_change':
                if self.burst and self.active_rule['id']==self.motion['id'] and self.active_rule['hold']==0:self._return()
                return
            if result!='detected':raise ValueError('Unknown detection result')
            fresh=not self.burst or self.active_rule['id']!=self.motion['id']
            if fresh:
                self.active_rule=dict(self.motion)
                if self.active_rule['return_mode'] is None:self.active_rule['return_mode']='previous' if self.current is not None else 'none'
                self.burst=True
                self.motion_grid=Grid(observed,self.motion['interval'],index=1 if data.get('image_saved') else 0,trigger='motion')
                self.timing_id+=1;self.motion_tid=self.timing_id
                self.late=0
            self.hold_until=observed+self.motion['hold'] if self.motion['hold']>0 else None
            self.record('motion_trigger' if fresh else 'motion_retrigger',source='detector',rule_id=self.motion['id'],hold_until=self.hold_until)
            return
        elif action=='runtime_settle':old=self.runtime_settle;self.runtime_settle=bool(data['value'])
        elif action=='quit':self.stopped='requested'
        else:raise ValueError(f'Unknown action: {action}')
        if source=='schedule' and 'program_row' in data:self.program_row=data['program_row']
        self.record('runtime_event',source=source,action=action,old=old,new=data,result='OK')

    def _return(self):
        rule=self.active_rule
        self.burst=False;self.hold_until=None;self.motion_grid=None;self.active_rule=None;self.late=0
        self.normal_allowed=bool(rule and rule['return_mode']=='previous' and self.normal is not None)
        if self.normal:self.normal.future(self.time,include_equal=False)
        self.record('motion_return',source='runtime',return_mode=rule['return_mode'] if rule else None)

    @property
    def next_capture(self):
        if self.stopped or 'settle' in self.pauses:return None
        if self.manual:return self.manual[0]
        return self.grid.due if self.grid and not self.pauses else None

    def next_wakeup(self):
        candidates=[v for v in (self.next_capture,self.hold_until,self.duration) if v is not None]
        if self._queue:candidates.append(self._queue[0][0])
        return max(self.time,min(candidates)) if candidates and not self.stopped else None

    def _drop(self,count,reason,**details):
        if count:
            first=self.cycle+1;self.cycle+=count;self.dropped+=count
            self.record('drop',source='runtime',reason=reason,count=count,first_cycle=first,last_cycle=self.cycle,**details)

    def discard_expired(self,reason="capture_window_expired"):
        """Batch-retire expired automatic slots on their unchanged original grid."""
        grid=self.grid
        if self.capture_window is None or grid is None or self.pauses or self.stopped:return
        offset=self.capture_window.offset(grid.interval)
        if self.time<grid.due+offset:return
        first=grid.index;first_target=grid.due
        index=int(((self.time-grid.origin-offset)/grid.interval).to_integral_value(rounding=ROUND_FLOOR))+1
        count=index-first
        grid.index=index
        self._drop(count,reason,classification='MISSED',
                   grid_origin_s=grid.origin,interval_s=grid.interval,first_grid_index=first,
                   first_target_s=first_target,last_target_s=first_target+(count-1)*grid.interval,
                   latest_start_offset_s=offset,capture_budget_s=self.capture_window.budget_s,
                   capture_safety_s=self.capture_window.safety_s,continued=True)

    def begin(self,at):
        self.advance(at)
        self.discard_expired()
        due=self.next_capture
        if due is None or due>self.time or self.stopped:return None
        manual=bool(self.manual)
        grid=self.grid
        if manual:
            self.manual.pop(0)
            if grid and not self.pauses and grid.due<=self.time:
                # Exactly the currently due automatic slot yields to the command.
                grid.index+=1;self._drop(1,'capture_override')
        self.cycle+=1
        trigger='capture' if manual else grid.trigger
        self.attempt=Attempt(self.cycle,self.number,self.time,None if manual or trigger=='motion' and grid.index==0 else due,
                             trigger,None if manual else grid,self.motion_tid if self.burst else self.normal_tid)
        return self.attempt

    def finish(self,at,*,saved=True,failure_id=None):
        if self.attempt is None:raise RuntimeError('No active cycle')
        end=D(at);a=self.attempt
        if end<a.start:raise ValueError('Cycle end precedes start')
        self.attempt=None
        if saved:
            self.saved+=1;self.number+=1;self.completed_cycle=a.cycle;self.failures.fresh_frame()
        else:
            self.failed+=1
            if failure_id is not None and self.failures.failed(failure_id):self.stopped='camera_failures'
        if a.grid is not None:a.grid.index+=1
        self.advance(end)
        return a

    def finalize_wait(self,at):
        self.advance(at)
        if self.stopped:return None
        grid=self.grid
        if self.capture_window is not None:
            self.discard_expired()
        elif grid and not self.pauses and not self.manual:
            if grid.due<self.time:
                token=self.saved+self.failed
                if getattr(self,'_late_token',None)!=token:self.late+=1;self._late_token=token
                if self.mode=='strict' or self.late>=self.adaptive_limit:
                    self._drop(grid.future(self.time),'overrun');self.late=0
            else:self.late=0
        target=self.next_wakeup()
        return None if target is None else max(D(0),target-self.time)

    def camera_recovered(self,at):
        self.advance(at)
        if self.capture_window is not None:self.discard_expired()
        elif self.grid and not self.pauses:self._drop(self.grid.future(self.time,include_equal=False),'camera_unavailable')
        self.late=0
        self.record('reference_reset',source='camera')
