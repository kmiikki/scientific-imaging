"""Camera setting intent shared by backends; no native control writes."""
from copy import deepcopy
from camera_shared.errors import ControlRejected


class ExposureReadbackTracker:
    """Track confirmed exposure settings, never image acceptance or camera I/O.

    The caller supplies a JSON-compatible identity for the fixed capture and
    controls. Only a completed, independently verified measurement may enter.
    Reported microseconds are camera metadata, not measured integration times.
    """
    def __init__(self):
        self._configuration = None
        self._seen = {}
        self._previous = None
        self.generation = 0
        self.observations = 0

    def observe(self, configuration, requested_us, reported_us, *, phase, verified):
        if phase != 'measurement' or verified is not True:
            return None
        import hashlib
        import json
        for value in (requested_us, reported_us):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError('Exposure readbacks require positive integer microseconds')
        identity = json.dumps(configuration, sort_keys=True, allow_nan=False,
                              separators=(',', ':'))
        if identity != self._configuration:
            self._configuration = identity
            self._seen.clear()
            self._previous = None
            self.observations = 0
            self.generation += 1
        requests = self._seen.get(reported_us, set())
        previous = self._previous
        result = dict(requested_exposure_us=requested_us,
                      reported_exposure_us=reported_us,
                      new_setting=reported_us not in self._seen,
                      different_request_same_setting=bool(requests - {requested_us}),
                      same_as_previous=previous is not None and previous[1] == reported_us,
                      configuration_id=hashlib.sha256(identity.encode()).hexdigest(),
                      generation=self.generation)
        self._seen.setdefault(reported_us, set()).add(requested_us)
        self._previous = (requested_us, reported_us)
        self.observations += 1
        return result

def candidate_settings(current,action,value,readback):
    new=deepcopy(current)
    exp=new.setdefault('exposure',{});wb=new.setdefault('white_balance',{})
    if action=='exposure':
        exp['auto']=value=='auto'
        if value!='auto':exp['exposure_ms']=value
    elif action=='gain':
        exp['gain_auto']=value=='auto'
        if value!='auto':exp['gain']=value
    elif action=='ct':
        wb['auto']=value=='auto'
        if value!='auto':
            wb.update(manual_mode='ct',ct_k=value)
            wb.pop('rgain',None);wb.pop('bgain',None)
    elif action in ('rgain','bgain'):
        wb.update(auto=False,manual_mode='gains');wb.pop('ct_k',None)
        for k in ('rgain','bgain'):
            if k not in wb:
                if readback.get(k) is None:raise ControlRejected('Both channel gains must be available')
                wb[k]=readback[k]
        wb[action]=value
    else:raise ControlRejected('Unknown camera control')
    return new


