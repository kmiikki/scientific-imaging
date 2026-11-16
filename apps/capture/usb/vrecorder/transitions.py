"""One bounded serialized desired-state path for manual and program requests."""
from collections import deque
from concurrent.futures import Future
from copy import deepcopy
import threading
import time


class TransitionEngine:
    def __init__(self,validate,apply,current,event,*,clock=time.monotonic):
        self.validate=validate;self.apply=apply;self.current=current;self.callback=event;self.clock=clock
        self.cv=threading.Condition();self.pending=deque();self.active=None;self.closed=False;self.thread=None;self.counter=0
    def event(self,kind,**data):
        try:self.callback(kind,**data)
        except Exception:pass # diagnostics cannot prevent completion/cleanup
    def request(self,values,*,source='manual',provenance=None,wait=True):
        guard=getattr(self,'admission',None)
        if guard:guard(source,provenance or {})
        values=self.validate(dict(values)) # validation precedes any clip/camera mutation
        if source not in ('manual','program'):raise ValueError('invalid transition source')
        future=Future()
        with self.cv:
            if self.closed:raise RuntimeError('transition engine closed')
            if any(r and r.get('operation_kind') == 'barrier' for r in (self.active,*self.pending)):
                raise RuntimeError('busy: canonical application operation in flight')
            self.counter+=1
            row=dict(id=self.counter,source=source,values=values,requested_monotonic_s=self.clock(),provenance=deepcopy(provenance or {}),future=future,field_sources={k:source for k in values},operation_kind='settings')
            self.event('transition_requested',**{k:v for k,v in row.items() if k not in ('future','effect')})
            # Only one pending desired-state transaction. Keep prior parameters not
            # addressed by the new input; explicitly retire superseded requests.
            if self.pending:
                previous=self.pending.pop();merged=dict(previous['values']);merged.update(values);row['values']=merged
                row['field_sources']=dict(previous['field_sources']);row['field_sources'].update({k:source for k in values})
                row['contributors']=previous.get('contributors',[])+[{k:v for k,v in previous.items() if k not in ('future','contributors')}]
                row['contributors']=row['contributors'][-64:] # bounded diagnostic detail; all inputs already logged
                self.event('transition_coalesced',superseded_id=previous['id'],replacement_id=row['id'],retained_values=merged)
                previous['future'].outcome='coalesced';previous['future'].set_result(None)
            self.pending.append(row)
            if self.thread is None:
                self.thread=threading.Thread(target=self._run,name='vrecorder-transition',daemon=True);self.thread.start()
            self.cv.notify()
        if not wait:return future
        result=future.result()
        with self.cv:
            while self.active is row:self.cv.wait()
        return result
    def barrier(self,effect,*,provenance=None):
        """One non-coalescible lifecycle action on the EXISTING worker."""
        future=Future()
        with self.cv:
            if self.closed:raise RuntimeError('transition engine closed')
            if self.active or self.pending:raise RuntimeError('barrier requires quiescent engine')
            self.counter+=1
            row=dict(id=self.counter,source='program',values={},operation_kind='barrier',effect=effect,
                     provenance=deepcopy(provenance or {}),requested_monotonic_s=self.clock(),
                     future=future,field_sources={})
            self.pending.append(row)
            self.event('transition_barrier_requested',id=row['id'],provenance=row['provenance'])
            if self.thread is None:
                self.thread=threading.Thread(target=self._run,name='vrecorder-transition',daemon=True);self.thread.start()
            self.cv.notify()
        return future
    def _run(self):
        while True:
            with self.cv:
                while not self.pending and not self.closed:self.cv.wait()
                if self.closed and not self.pending:return
                row=self.pending.popleft();self.active=row
            info={k:v for k,v in row.items() if k not in ('future','effect')}
            try:
                self.event('transition_started',**info,old_state=self.current())
                result=row['effect'](info) if row.get('operation_kind')=='barrier' else self.apply(row['values'],info)
                self.event('transition_applied',**info,new_state=self.current(),applied_monotonic_s=self.clock())
                row['future'].outcome='applied';row['future'].set_result(result)
            except Exception as exc:
                self.event('transition_failed',**info,error=str(exc));row['future'].set_exception(exc)
                # A hard apply failure must not drain pending program transitions.
                with self.cv:
                    while self.pending:
                        failed=self.pending.popleft();failed['future'].set_exception(RuntimeError('prior transition failed'))
                        self.event('transition_failed',id=failed['id'],source=failed['source'],error='prior transition failed')
            finally:
                with self.cv:self.active=None;self.cv.notify_all()
    def cancel_pending(self,source):
        with self.cv:
            if self.pending:
                row=self.pending[0]
                retained={k:v for k,v in row['values'].items() if row['field_sources'][k]!=source}
                if retained==row['values']:return
                self.pending.popleft();row['future'].outcome='cancelled';row['future'].set_result(None)
                self.event('transition_cancelled',id=row['id'],source=source,reason='program stopped before apply',retained_values=retained)
                if retained:
                    # Do not cancel earlier manual fields retained by a merged request.
                    self.counter+=1;self.pending.append(dict(row,id=self.counter,source='manual',values=retained,
                        field_sources={k:'manual' for k in retained},future=Future(),provenance={'retained_after_program_stop':row['id']}))
                    self.event('transition_retained_manual',id=self.counter,values=retained)
                self.cv.notify_all()
    def status(self):
        with self.cv:return dict(active=None if self.active is None else {k:v for k,v in self.active.items() if k not in ('future','effect')},pending=len(self.pending),pending_limit=1)
    def close(self,timeout):
        with self.cv:
            self.closed=True
            while self.pending:
                row=self.pending.popleft();row['future'].set_exception(RuntimeError('session closing'))
                self.event('transition_failed',id=row['id'],source=row['source'],error='session closing')
            self.cv.notify_all()
        if self.thread:
            self.thread.join(timeout)
            if self.thread.is_alive():raise TimeoutError('active transition did not close within deadline')
