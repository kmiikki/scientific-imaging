"""Bounded JSON v1 timed desired-state events; ramps expanded at load, never live."""
from copy import deepcopy
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import threading
import time


def numeric(value,label,*,positive=False):
    if isinstance(value,bool) or not isinstance(value,(int,float)):raise ValueError(label+' must be a finite number')
    try:number=Fraction(str(value))
    except (ValueError,ZeroDivisionError):raise ValueError(label+' must be finite') from None
    if number<0 or (positive and number==0):raise ValueError(label+' outside range')
    return number


def expand_program(doc,validate):
    if not isinstance(doc,dict) or set(doc)-{'version','events','ramps'} or type(doc.get('version')) is not int or doc['version']!=1:raise ValueError('unsupported program schema/version')
    events=doc.get('events',[]);ramps=doc.get('ramps',[])
    if not isinstance(events,list) or not isinstance(ramps,list):raise ValueError('events/ramps must be lists')
    if len(events)+len(ramps)>4096:raise ValueError('program too large')
    generated=[]
    def append(at,values):
        try:at_float=float(at)
        except OverflowError:raise ValueError('expanded event time must be finite') from None
        if not math.isfinite(at_float):raise ValueError('expanded event time must be finite')
        if len(generated)>=4096:raise ValueError('expanded program exceeds 4096 events')
        try:validated=validate(values)
        except ValueError as exc:raise ValueError(f'program at {float(at):g}s: {exc}') from exc
        generated.append((at,validated))
    for event in events:
        if not isinstance(event,dict) or set(event)-{'at_s','fps','recording','preview'} or 'at_s' not in event:raise ValueError('invalid event fields')
        append(numeric(event['at_s'],'at_s'),{k:v for k,v in event.items() if k!='at_s'})
    for ramp in ramps:
        if not isinstance(ramp,dict) or ramp.get('parameter')!='fps':raise ValueError('ramps support fps only')
        start=numeric(ramp.get('start_s'),'start_s')
        if ramp.get('type')=='values':
            if set(ramp)!={'type','parameter','start_s','hold_s','values'} or not isinstance(ramp['values'],list) or not ramp['values']:raise ValueError('invalid values ramp')
            hold=numeric(ramp['hold_s'],'hold_s',positive=True)
            for i,value in enumerate(ramp['values']):append(start+i*hold,{'fps':value})
        elif ramp.get('type')=='linear':
            if set(ramp)!={'type','parameter','start_s','from','to','duration_s','step_s'}:raise ValueError('invalid linear ramp')
            duration=numeric(ramp['duration_s'],'duration_s',positive=True);step=numeric(ramp['step_s'],'step_s',positive=True)
            first=numeric(ramp['from'],'from',positive=True);last=numeric(ramp['to'],'to',positive=True)
            if duration/step>4095:raise ValueError('linear ramp exceeds event bound')
            points=[i*step for i in range(int(duration//step)+1)]
            if points[-1]!=duration:points.append(duration)
            for offset in points:append(start+offset,{'fps':float(first+(last-first)*offset/duration)})
        else:raise ValueError('unsupported ramp type')
    merged={}
    for at,values in generated:
        target=merged.setdefault(at,{})
        for key,value in values.items():
            if key in target and target[key]!=value:raise ValueError(f'conflicting {key} at {float(at):g}s')
            target[key]=value
    if not merged:raise ValueError('empty program')
    return [dict(id=i,at_s=float(at),**values) for i,(at,values) in enumerate(sorted(merged.items()))]


class Program:
    def __init__(self,engine,event,*,clock=time.monotonic):
        self.engine=engine;self.callback=event;self.clock=clock;self.lock=threading.RLock()
        self.state='unloaded';self.timeline=[];self.origin=None;self.offset=0.;self.index=0;self.last=None;self.futures=[];self.identity={}
    def event(self,kind,**data):
        try:self.callback(kind,**data)
        except Exception:pass # diagnostics cannot strand the session on close
    def fail(self,error):
        with self.lock:
            self.offset=self.elapsed();self.state='failed';self.event('program_failed',error=str(error))
    def elapsed(self):
        with self.lock:return self.offset+(self.clock()-self.origin if self.state=='running' else 0)
    def load(self,path):
        with self.lock:
            if self.state in ('running','paused') or any(not f.done() for f,e in self.futures):raise RuntimeError('stop program and finish active transition before loading')
            if Path(path).stat().st_size>1024*1024:raise ValueError('program file exceeds 1 MiB')
            raw=Path(path).read_bytes()
            if len(raw)>1024*1024:raise ValueError('program file exceeds 1 MiB')
            # Duplicate JSON keys are ambiguous, not silently last-wins.
            def pairs(rows):
                result={}
                for key,value in rows:
                    if key in result:raise ValueError('duplicate JSON key '+key)
                    result[key]=value
                return result
            timeline=expand_program(json.loads(raw,object_pairs_hook=pairs),self.engine.validate)
            self.timeline=timeline;self.identity=dict(path=str(Path(path).resolve()),sha256=hashlib.sha256(raw).hexdigest(),version=1,expanded_events=deepcopy(timeline))
            self.state='loaded';self.offset=0;self.index=0;self.last=None;self.futures=[]
            self.event('program_loaded',program=self.identity)
    def start(self):
        with self.lock:
            if not self.timeline or self.state not in ('loaded','stopped','completed'):raise RuntimeError('program start requires loaded/stopped/completed')
            if any(not f.done() for f,e in self.futures):raise RuntimeError('wait for active program transition before restart')
            # State-dependent ROI/exposure support may have changed since load.
            for event in self.timeline:self.engine.validate({k:v for k,v in event.items() if k not in ('id','at_s')})
            self.state='running';self.offset=0.;self.origin=self.clock();self.index=0;self.last=None;self.futures=[]
            self.event('program_started',program_hash=self.identity['sha256']);self.poll()
    def pause(self):
        with self.lock:
            if self.state!='running':raise RuntimeError('program is not running')
            self.offset=self.elapsed();self.state='paused';self.event('program_paused',program_elapsed_s=self.offset)
    def resume(self):
        with self.lock:
            if self.state!='paused':raise RuntimeError('program is not paused')
            self.origin=self.clock();self.state='running';self.event('program_resumed',program_elapsed_s=self.offset)
    def stop(self):
        with self.lock:
            if self.state in ('unloaded','failed','completed','stopped'):return
            self.offset=self.elapsed();self.state='stopped';self.engine.cancel_pending('program');self.event('program_stopped',program_elapsed_s=self.offset)
    def poll(self):
        # Called from UI/session wait; never from the transition worker itself.
        if threading.current_thread() is self.engine.thread:return
        with self.lock:
            remaining=[]
            for future,events in self.futures:
                if not future.done():remaining.append((future,events));continue
                try:future.result()
                except Exception as exc:
                    self.offset=self.elapsed();self.state='failed';self.event('program_failed',error=str(exc));return
                if getattr(future,'outcome',None) not in ('coalesced','cancelled'):self.last=events[-1]
            self.futures=remaining
            if self.state!='running':return
            now=self.elapsed();due=[]
            while self.index<len(self.timeline) and self.timeline[self.index]['at_s']<=now:
                due.append(self.timeline[self.index]);self.index+=1
            if due:
                values={}
                for event in due:values.update({k:v for k,v in event.items() if k not in ('id','at_s')})
                for event in due[:-1]:self.event('program_event_coalesced',event=event,replacement_event_id=due[-1]['id'],request_seen_at_s=now)
                provenance=dict(program_hash=self.identity['sha256'],program_file=self.identity['path'],events=deepcopy(due),scheduled_at_s=due[-1]['at_s'],request_seen_at_s=now,program_clock_origin=self.origin,program_clock_offset=self.offset)
                try:future=self.engine.request(values,source='program',provenance=provenance,wait=False)
                except Exception as exc:
                    self.offset=self.elapsed();self.state='failed';self.event('program_failed',error=str(exc));return
                self.futures.append((future,due))
            if self.index==len(self.timeline) and not self.futures:
                self.offset=self.elapsed();self.state='completed';self.event('program_completed',program_elapsed_s=self.offset)
    def status(self):
        with self.lock:return dict(state=self.state,elapsed_s=self.elapsed(),next_event=deepcopy(self.timeline[self.index]) if self.index<len(self.timeline) else None,last_applied_event=deepcopy(self.last),pending_transition=self.engine.status(),identity=deepcopy(self.identity))
