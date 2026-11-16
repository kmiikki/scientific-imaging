"""Replay settings and user changes scoped to the last explicit schedule row."""
from copy import deepcopy


def camera_intent(settings):
    """Ignore inactive manual values when comparing automatic control modes."""
    value=deepcopy(settings)
    exp=value.get('exposure',{})
    if exp.get('auto') is True:exp.pop('exposure_ms',None)
    if exp.get('gain_auto') is True:exp.pop('gain',None)
    if exp.get('gain_auto') is False:exp.pop('gain_auto',None)
    wb=value.get('white_balance',{})
    if wb.get('auto') is True:
        for key in ('manual_mode','ct_k','rgain','bgain'):wb.pop(key,None)
    elif wb.get('manual_mode')=='ct':wb.pop('manual_mode',None)
    return value


def active_settings(settings,machine,output,preview):
    result=deepcopy(settings)
    result['schedule']=None
    result['output']=deepcopy(output)
    result['camera']['settings']=camera_intent(result['camera']['settings'])
    result['capture']['interval_s']=None if machine.current is None or not machine.normal_allowed else float(machine.current)
    result['capture']['runtime_settle']=machine.runtime_settle
    result['preview']['enabled']=preview.enabled
    result['detection']['enabled']=machine.motion is not None
    if machine.motion is not None:
        rule=machine.motion
        result['detection']['motion_capture'].update(interval_s=float(rule['interval']),hold_s=float(rule['hold']))
        result['detection']['motion_capture']['return']=rule['return_mode']
    return result


def get(settings,path):
    value=settings
    for part in path.split('.'):value=value[part]
    return value


class FinalChanges:
    def __init__(self):
        self.program_row=0
        self.baselines={}
    def sync(self,machine):
        if self.program_row!=machine.program_row:
            self.program_row=machine.program_row
            self.baselines.clear()
    def record(self,machine,path,old,new):
        self.sync(machine)
        if path=='camera.settings':old,new=camera_intent(old),camera_intent(new)
        if old==new:return
        baseline=self.baselines.setdefault(path,deepcopy(old))
        if new==baseline:self.baselines.pop(path)
    def remaining(self,machine,settings):
        self.sync(machine)
        return [path for path,baseline in self.baselines.items() if get(settings,path)!=baseline]
