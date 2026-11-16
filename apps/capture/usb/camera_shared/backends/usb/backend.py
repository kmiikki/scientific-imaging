"""USB backend boundary; usable by any capture application."""
from capture_common.values import ConfigError
from .acquisition import USBCamera, select_camera
from camera_shared.errors import AcquisitionError, CameraDisconnected

class USBBackend:
    name = "USB"

    def validate(self, settings):
        e,w=settings.get('exposure',{}),settings.get('white_balance',{})
        if e.get('auto') is False and 'exposure_ms' not in e:
            raise ConfigError('Manual exposure requires exposure_ms before USB capture.')
        if w.get('auto') is False and not ('ct_k' in w or {'rgain','bgain'}<=set(w)):
            raise ConfigError('Manual white balance requires CT or both channel gains.')
        if e.get('ev',0)!=0:
            raise ConfigError('Exposure compensation is not implemented in this USB adapter.')

    def select(self, selector):
        return select_camera(selector)

    def open(self, identity, settings, *, generation=1):
        selector={k:identity[k] for k in ('key','serial','by_id','instance_id') if identity.get(k)}
        if not selector and identity.get('device') is not None:selector={'device':identity['device']}
        if not selector:raise AcquisitionError('Cannot reopen camera without a stable selector')
        try:current=select_camera(selector)
        except ValueError as exc:
            if 'matched 0 devices' in str(exc):
                raise CameraDisconnected('Physical camera disappeared: '+str(exc)) from exc
            raise AcquisitionError('Physical camera identity could not be verified: '+str(exc)) from exc
        return USBCamera(current,settings,generation=generation)
