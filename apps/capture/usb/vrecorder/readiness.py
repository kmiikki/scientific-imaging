"""Session stabilization, driven by monotonic time and validated delivery events.

No image inspection or camera I/O. Mode/control hooks are future backend contracts,
not runtime switching features. A generation token excludes stale mode events.
"""
import math
import threading
import time


def seconds(value):
    if not math.isfinite(value) or value < 0:
        raise ValueError('settle seconds must be finite and nonnegative')
    return float(value)


class Readiness:
    def __init__(self, startup_warmup_seconds=2.0, control_settle_seconds=0.0,
                 mode_settle_frames=1, *, clock=time.monotonic):
        self.startup_seconds=seconds(startup_warmup_seconds)
        self.control_seconds=seconds(control_settle_seconds)
        if isinstance(mode_settle_frames,bool) or not isinstance(mode_settle_frames,int) or mode_settle_frames < 1:
            raise ValueError('mode settle frames must be a positive integer')
        self.mode_frames=mode_settle_frames;self.clock=clock;self.lock=threading.RLock()
        self.generation=0;self.mode_generation=0;self.control_generation=0
        self.active=False;self.first=None;self.startup_completed=None
        self.mode=None;self.control=None;self.mode_applied=False;self.control_applied=False

    def capture_started(self):
        with self.lock:
            self.generation+=1;self.active=True;self.first=None;self.startup_completed=None
            self.mode=None;self.control=None;self.mode_applied=False;self.control_applied=False

    def capture_stopped(self):
        with self.lock:self.active=False

    def frame_received(self):
        """Only call after a complete nonempty packet from the persistent owner."""
        with self.lock:
            if not self.active:return
            if self.first is None:self.first=self.clock()
            self._refresh()

    def _refresh(self):
        now=self.clock()
        if self.active and self.first is not None and self.startup_completed is None and now-self.first>=self.startup_seconds:
            self.startup_completed=now-self.first
        if self.control and self.control['applied_at'] is not None and now-self.control['applied_at']>=self.control['seconds']:
            self.control['pending']=False
        return now

    def begin_mode_change(self, *, verification_required=True):
        with self.lock:
            if not self.active:raise RuntimeError('mode settle requires active capture')
            self.mode_generation+=1;token=self.mode_generation
            self.mode=dict(token=token,pending=True,applied=False,verification_required=verification_required,frames=0)
            return token

    def mode_applied_verified(self, token, *, verified=False):
        with self.lock:
            if not self.mode or token!=self.mode['token']:return False
            if self.mode['verification_required'] and not verified:return False
            self.mode['applied']=True;self.mode['frames']=0;self.mode_applied=True
            return True

    def new_mode_frame(self, token):
        """Backend attests that this valid frame belongs to the applied new mode."""
        with self.lock:
            if not self.mode or token!=self.mode['token'] or not self.mode['applied']:return False
            self.mode['frames']+=1
            if self.mode['frames']>=self.mode_frames:self.mode['pending']=False
            return not self.mode['pending']

    def begin_control_change(self, *, settle_seconds=None, verification_required=True):
        with self.lock:
            if not self.active:raise RuntimeError('control settle requires active capture')
            delay=self.control_seconds if settle_seconds is None else seconds(settle_seconds)
            self.control_generation+=1
            self.control=dict(token=self.control_generation,pending=True,applied_at=None,seconds=delay,verification_required=verification_required)
            return self.control_generation

    def control_applied_verified(self, token, *, verified=False):
        with self.lock:
            if not self.control or token!=self.control['token']:return False
            if self.control['verification_required'] and not verified:return False
            self.control['applied_at']=self.clock();self.control_applied=True
            self._refresh();return True

    def summary(self):
        with self.lock:
            self._refresh()
            mode_pending=bool(self.mode and self.mode['pending'])
            control_pending=bool(self.control and self.control['pending'])
            ready=self.active and self.startup_completed is not None and not mode_pending and not control_pending
            state='READY' if ready else 'WARMING_UP' if self.active and self.first is not None else 'NOT_READY'
            return dict(state=state,capture_active=self.active,capture_generation=self.generation,first_frame_received=self.first is not None,
                        startup_warmup_required=self.generation>0,startup_warmup_seconds_requested=self.startup_seconds,
                        startup_warmup_seconds_actual=self.startup_completed,
                        startup_warmup_complete=self.startup_completed is not None,
                        startup_warmup_completed_before_recording=ready,
                        mode_settle_applied=self.mode_applied,mode_settle_pending=mode_pending,
                        mode_settle_frames_requested=self.mode_frames,control_settle_applied=self.control_applied,
                        control_settle_pending=control_pending,control_settle_seconds_requested=self.control['seconds'] if self.control else self.control_seconds,
                        timing_origin='first complete nonempty owner packet received; monotonic arrival, not packet PTS or exposure start')

    def require_ready(self):
        info=self.summary()
        if info['state']!='READY':raise RuntimeError('capture is not READY: '+info['state'])
        return info


def add_readiness_arguments(parser):
    parser.add_argument('--startup-warmup-seconds',type=float,default=2.0,
                        help='session warm-up after first delivered frame, not launch')
    parser.add_argument('--control-settle-seconds',type=float,default=0.0,
                        help='future control-change settle delay; separate from startup')
    parser.add_argument('--mode-settle-frames',type=int,default=1,
                        help='future mode-change valid frame count after apply/verification')
