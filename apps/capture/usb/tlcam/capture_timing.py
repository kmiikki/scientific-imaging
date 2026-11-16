"""Pure capture-window admission and bounded timing diagnostics; no I/O/retry."""
from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from capture_common.values import seconds as D

ON_TIME_TOLERANCE_S=D('0.001')
CAPTURE_SAFETY_S=D('0.001')


def estimate_capture_budget(camera_settings):
    """Manual exposure plus one source period as readout/dispatch allowance.

    AE has no authoritative exposure duration here: source period is only an
    estimate. Encode, disk, readback and terminal time are deliberately excluded.
    In camera-free simulation missing source FPS leaves only known exposure.
    """
    exposure=camera_settings.get('exposure',{})
    exp=D(exposure.get('exposure_ms',0) or 0)/1000 if exposure.get('auto') is False else D(0)
    fps=camera_settings.get('stream',{}).get('fps')
    period=D(1)/D(fps,zero=False) if fps else D(0)
    return exp+period


@dataclass(frozen=True)
class CaptureWindow:
    budget_s: Decimal
    safety_s: Decimal=CAPTURE_SAFETY_S
    on_time_tolerance_s: Decimal=ON_TIME_TOLERANCE_S

    def __post_init__(self):
        for key in ('budget_s','safety_s','on_time_tolerance_s'):
            object.__setattr__(self,key,D(getattr(self,key)))

    def offset(self,interval):
        interval=D(interval,zero=False)
        offset=min(interval/2,interval-self.budget_s-self.safety_s)
        if offset<=0:raise ValueError('Capture budget plus safety leaves no valid scheduled capture window; increase interval or change source/exposure')
        return offset

    def classify(self,start,target,interval):
        start=D(start);target=D(target);interval=D(interval,zero=False)
        late=start-target
        status='MISSED' if start>=target+self.offset(interval) else 'ON_TIME' if abs(late)<=self.on_time_tolerance_s else 'DELAYED' if late>0 else 'EARLY'
        return dict(timing_classification=status,lateness_s=str(late),relative_lateness=str(late/interval),
                    capture_budget_s=str(self.budget_s),capture_safety_s=str(self.safety_s),
                    latest_start_s=str(target+self.offset(interval)),on_time_tolerance_s=str(self.on_time_tolerance_s))


class LagDiagnostics:
    """Four material-lag samples per timing grid; labels never force resync.

    Stable-band = max(2 * precision tolerance, 1% of mean material lag).
    This band labels trend only and cannot change capture admission/publication.
    On-time precision jitter clears material-lag history.
    """
    def __init__(self):self.values=deque(maxlen=4);self.timing_id=None
    def observe(self,late,timing_id,tolerance=ON_TIME_TOLERANCE_S):
        late=Decimal(str(late));tolerance=D(tolerance)
        if timing_id!=self.timing_id:self.values.clear();self.timing_id=timing_id
        if abs(late)<=tolerance:self.values.clear();return 'ON_TIME'
        if late<0:self.values.clear();return 'EARLY'
        self.values.append(late)
        if len(self.values)<4:return 'DELAYED'
        band=max(2*tolerance,sum(self.values)/len(self.values)/100)
        if max(self.values)-min(self.values)<=band:return 'STALLED'
        differences=[b-a for a,b in zip(self.values,list(self.values)[1:])]
        if all(d<0 for d in differences) and self.values[0]-self.values[-1]>band:return 'RECOVERING'
        if all(d>0 for d in differences) and self.values[-1]-self.values[0]>band:return 'DIVERGING'
        return 'DELAYED'
