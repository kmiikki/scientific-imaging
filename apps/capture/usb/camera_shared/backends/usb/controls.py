"""One verified control implementation shared by startup and live transactions."""
from copy import deepcopy
import math
from camera_shared.backends.usb import camera_usb as usb
from camera_shared.errors import ControlRejected, ControlFatal
from camera_shared.controls import candidate_settings
from .exposure_quirks import select_exposure_mapping, exposure_mapping_notices, LIFECAM_QUIRK


class CameraControls:
    def __init__(self,camera,cap,linux,*,fixed_fps=False):
        self.camera=camera;self.cap=cap;self.linux=linux;self.settings={}
        self.fixed_fps=fixed_fps
        self.exposure_mapping=None;self.applied_exposure_raw=None
        if linux:self.source='v4l2-control-readback'
        else:
            from camera_shared.backends.usb import camera_usb_windows as win
            self.win=win;self.caps=win.get_control_capabilities(camera)
            self.source='directshow-control-readback'
    def prepare(self,settings):
        if self.linux:
            from camera_shared.backends.usb.camera_capture_usb import requested_controls, validate_control
            controls=usb.get_controls(self.camera)
            self.exposure_mapping=select_exposure_mapping(self.camera,controls,backend='v4l2')
            clean=deepcopy(settings);exp=clean.get('exposure',{})
            auto_gain=exp.pop('gain_auto',None)
            if auto_gain is True:exp.pop('gain',None)
            pairs=requested_controls(clean,controls,exposure_mapping=self.exposure_mapping)
            auto_name=next((n for n in ('autogain','gain_automatic','gain_auto') if n in controls),None)
            if auto_gain is not None:
                if auto_gain and not auto_name:raise ControlRejected('Independent automatic gain is not supported by this camera')
                if auto_name:pairs.insert(0,(auto_name,validate_control(controls,auto_name,int(auto_gain))))
            # Video opts in; still/preview clients retain their existing policy.
            if self.fixed_fps and 'exposure_dynamic_framerate' in controls:
                pairs.append(('exposure_dynamic_framerate',validate_control(controls,'exposure_dynamic_framerate',0)))
            return pairs
        e,w=settings.get('exposure',{}),settings.get('white_balance',{})
        if e.get('gain_auto'):raise ControlRejected('Independent automatic gain is not supported by the DirectShow helper')
        if not w.get('auto',True) and w.get('manual_mode','ct')!='ct':raise ControlRejected('DirectShow helper does not support channel gains')
        # Validate native ranges/capability flags before any DirectShow write.
        requests=[]
        if 'auto' in e:
            requests.append(('exposure',None if e['auto'] else self.win.exposure_ms_to_raw(e['exposure_ms']),2 if e['auto'] else 1))
        if 'gain' in e:requests.append(('gain',e['gain'],1))
        if 'auto' in w:requests.append(('white_balance_temperature',None if w['auto'] else w['ct_k'],2 if w['auto'] else 1))
        for name,value,flag in requests:
            info=self.caps.get(name)
            if not info or not int(info.get('caps',0))&flag:raise ControlRejected(f'Unsupported DirectShow control/mode: {name}')
            if value is None:continue
            lo,hi,step=info['min'],info['max'],info.get('step',1) or 1
            if not lo<=value<=hi or not math.isclose((value-lo)/step,round((value-lo)/step),abs_tol=1e-8):
                raise ControlRejected(f'{name} is outside its native range or step')
        return None
    def apply(self,settings,*,changed=None):
        pairs=self.prepare(settings)
        if self.linux:
            for name,value in pairs:
                if not usb.set_control(self.camera,name,value):raise RuntimeError(f'Cannot set {name}={value}')
            observed=usb.get_controls(self.camera)
            for name,value in pairs:
                if observed.get(name,{}).get('value')!=value:raise RuntimeError(f'Control verification failed: {name}={value}')
        else:
            e,w=settings.get('exposure',{}),settings.get('white_balance',{})
            if changed in (None,'exposure') and e.get('auto') is True:self.win.set_auto_exposure(self.camera,True)
            elif changed in (None,'exposure') and e.get('auto') is False:self.win.set_exposure_ms(self.cap,e['exposure_ms'],self.caps)
            if changed in (None,'gain') and 'gain' in e:self.win.set_gain(self.cap,e['gain'],self.caps)
            if changed in (None,'ct','rgain','bgain') and 'auto' in w:self.win.set_auto_white_balance(self.cap,w['auto'])
            if changed in (None,'ct','rgain','bgain') and w.get('auto') is False:self.win.set_white_balance_temperature(self.cap,int(w['ct_k']))
        self.settings=deepcopy(settings)
        if self.linux:
            from camera_shared.backends.usb.camera_capture_usb import control_names
            self.applied_exposure_raw=dict(pairs).get(control_names(observed)['exposure'])
        return self.readback()
    def diagnostics(self):
        mapping=self.exposure_mapping
        return {} if mapping is None else {'exposure_mapping':mapping.diagnostic()}
    def notices(self):
        exp=self.settings.get('exposure',{})
        requested=exp.get('exposure_ms') if exp.get('auto') is False else None
        return exposure_mapping_notices(self.exposure_mapping,requested,self.applied_exposure_raw)
    def readback(self):
        if self.linux:
            from camera_shared.backends.usb.camera_capture_usb import control_names
            c=usb.get_controls(self.camera);n=control_names(c)
            def get(k):return c.get(n[k],{}).get('value')
            e=get('exposure')
            values=dict(exposure_ms=None if e is None else e/10,gain=get('gain'),ct=get('ct'),rgain=get('r'),bgain=get('b'))
            mapping=self.exposure_mapping
            if mapping is not None:
                manual=self.settings.get('exposure',{}).get('auto') is False
                values.update(exposure_raw=e,
                    exposure_requested_ms=self.settings.get('exposure',{}).get('exposure_ms') if manual else None,
                    exposure_applied_setting_ms=self.applied_exposure_raw/10 if manual and self.applied_exposure_raw is not None else None,
                    exposure_quirk=LIFECAM_QUIRK if mapping.active and manual else None,
                    exposure_mapping_diagnostic=mapping.reason,
                    exposure_readback_semantics='v4l2-setting-not-integration-time' if manual else 'auto-seed-setting-not-integration-time')
                if not manual:values['exposure_ms']=None
            return values
        v=self.win.read_runtime_controls(self.cap,self.caps)
        def valid(x):return x if isinstance(x,(int,float)) and math.isfinite(x) and x>=0 else None
        return dict(exposure_ms=valid(v['exposure_ms']),gain=valid(v['gain_raw']),ct=valid(v['wb_temperature']),rgain=None,bgain=None)
    def change(self,action,value):
        old=deepcopy(self.settings)
        observed=self.readback()
        native_before=usb.get_controls(self.camera) if self.linux else {}
        new=candidate_settings(old,action,value,observed)
        # Validate all requested controls before the first write.
        self.prepare(new)
        try:
            actual=self.apply(new) if self.linux else self.apply(new,changed=action)
            return dict(result='OK',settings=new,values=actual,source=self.source,
                        notices=self.notices() if action=='exposure' else [])
        except Exception as exc:
            # Restore the previous working settings, including previously implicit
            # gain/CT values when the failed transaction attempted to change them.
            restore=deepcopy(old)
            if action=='gain' and 'gain' not in restore.get('exposure',{}) and observed.get('gain') is not None:
                restore.setdefault('exposure',{})['gain']=observed['gain']
            if action=='gain':
                auto_name=next((n for n in ('autogain','gain_automatic','gain_auto') if n in native_before),None)
                if auto_name:restore.setdefault('exposure',{})['gain_auto']=bool(native_before[auto_name]['value'])
            try:actual=self.apply(restore)
            except Exception as rollback:
                raise ControlFatal(f'Control change failed ({exc}); previous working settings could not be restored ({rollback})') from rollback
            self.settings=old
            return dict(result='ROLLED_BACK',settings=old,values=actual,source=self.source,error=str(exc),notices=self.notices())
