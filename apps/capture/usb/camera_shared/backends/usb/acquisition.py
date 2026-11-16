"""Single-owner OpenCV process. A blocked native read can be terminated.

Only the child opens/releases the device. Frames are requested, not queued
continuously across the process boundary; the child drains between requests.
All deadlines use perf_counter, also used by SessionClock.
"""
import math
import multiprocessing as mp
import sys
import signal
import time
from pathlib import Path


from camera_shared.errors import AcquisitionError


def select_camera(selector):
    from camera_shared.backends.usb import camera_usb as usb
    cameras = usb.discover_cameras()
    def matches(c):
        for k,v in selector.items():
            actual = c.get(k)
            if k == 'device' and sys.platform.startswith('linux'):
                if actual is None or Path(actual).resolve() != Path(v).resolve():
                    return False
            elif str(actual).casefold() != str(v).casefold():
                return False
        return True
    found = [c for c in cameras if matches(c)]
    if len(found) != 1:
        choices = '\n'.join(f"  {c.get('key')}: {c.get('device', c.get('instance_id'))} — {c.get('name')}" for c in cameras)
        raise ValueError(f"Camera selection matched {len(found)} devices; select exactly one with --device/--camera-key.\n{choices}")
    if sys.platform=='win32' and not found[0].get('instance_id') and sum((c.get('key'),c.get('usb_interface'))==(found[0].get('key'),found[0].get('usb_interface')) for c in cameras)>1:
        raise ValueError('Multiple Windows cameras share this VID:PID. The bundled native-control helper cannot safely distinguish them; disconnect duplicates before capture.')
    return found[0]


def validate_mode(actual, resolution, stream, backend):
    """Validate property readback, not measured sensor cadence.

    DirectShow's integer FPS readback can differ from a fractional advertised
    mode (e.g. 7.5 -> 8). Permit only nearest-integer quantization, with an
    explicit warning. Never widen the V4L2 tolerance or accept other modes.
    """
    canonical = lambda value: 'YUYV' if value == 'YUY2' else value
    size_format = (actual['width'], actual['height'], canonical(actual['fourcc']))
    requested = (resolution['width'], resolution['height'], canonical(stream['fourcc']))
    fps, target = actual['fps'], stream['fps']
    valid = math.isfinite(fps) and fps > 0 and math.isfinite(target) and target > 0
    close = valid and math.isclose(fps, target, rel_tol=.01)
    quantized = (valid and backend == 'dshow' and not float(target).is_integer()
                 and float(fps).is_integer() and abs(fps - target) <= .500001)
    if size_format != requested or not (close or quantized):
        raise ValueError(f'Requested capture mode was not accepted: {actual}')
    if quantized and not close:
        return [f'DirectShow FPS readback: requested {target:g}, reported {fps:g}. '
                'Accepted as nearest-integer FPS approximation; actual frame cadence '
                'has not been measured. Timelapse interval is unchanged.']
    return []


def _worker(pipe, camera, settings):
    cap = None
    previous_sigint = signal.signal(signal.SIGINT, signal.SIG_IGN)
    try:
        import cv2
        from camera_shared.backends.usb import camera_usb as usb
        from camera_shared.backends.usb.camera_capture_usb import requested_controls, control_names
        target = usb.get_capture_target(camera)
        if not target:
            raise ValueError('Selected camera has no supported capture target')
        linux = target['backend'] == 'v4l2'
        if not linux and target['backend'] != 'dshow':
            raise ValueError('Only V4L2 and DirectShow capture are supported')
        cap = cv2.VideoCapture(target['device'] if linux else int(target['index']), cv2.CAP_V4L2 if linux else cv2.CAP_DSHOW)
        if not cap.isOpened():
            raise AcquisitionError('Cannot open selected USB camera')
        r,s = settings['resolution'], settings['stream']
        fourcc = 'YUY2' if not linux and s['fourcc']=='YUYV' else s['fourcc']
        for prop,value in ((cv2.CAP_PROP_FOURCC,cv2.VideoWriter_fourcc(*fourcc)),(cv2.CAP_PROP_FRAME_WIDTH,r['width']),(cv2.CAP_PROP_FRAME_HEIGHT,r['height']),(cv2.CAP_PROP_FPS,s['fps']),(cv2.CAP_PROP_BUFFERSIZE,1)):
            cap.set(prop,value)
        raw = int(cap.get(cv2.CAP_PROP_FOURCC))
        actual_fourcc = ''.join(chr((raw >> (8*i)) & 255) for i in range(4))
        actual = dict(width=int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),height=int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),fourcc=actual_fourcc,fps=cap.get(cv2.CAP_PROP_FPS))
        warnings = validate_mode(actual, r, s, target['backend'])
        from camera_shared.backends.usb.controls import CameraControls, ControlFatal
        controls=CameraControls(camera,cap,linux)
        controls.apply(settings)
        warnings.extend(getattr(controls,'notices',lambda:[])())
        readback=controls.readback
        source=controls.source
        info=dict(mode=actual,requested_mode=dict(width=r['width'],height=r['height'],fourcc=s['fourcc'],fps=s['fps']),fps_source='opencv-property-readback',fps_measured=False,warnings=warnings,controls=readback(),source=source,readback_perf=time.perf_counter())
        diagnostics=getattr(controls,'diagnostics',lambda:{})()
        if diagnostics:info['control_diagnostics']=diagnostics
        pipe.send(('ready',info))
        sequence=0
        while True:
            request=None
            if pipe.poll():
                request=pipe.recv()
                if request=='close': break
                if isinstance(request,dict) and request.get('action')=='control':
                    try:
                        reply=controls.change(request['control'],request['value'])
                    except ControlFatal as exc:
                        pipe.send(('control_fatal',str(exc)))
                        break
                    except Exception as exc:
                        reply=dict(result='REJECTED',error=str(exc),settings=controls.settings)
                    reply['at']=time.perf_counter()
                    pipe.send(('control',reply))
                    continue
                if request=='readback':
                    try: pipe.send(('readback',dict(values=readback(),source=source,at=time.perf_counter())))
                    except Exception as exc: pipe.send(('readback_error',str(exc)))
                    continue
            ok,pixels=cap.read()
            received=time.perf_counter()
            if not ok or pixels is None or pixels.shape[:2]!=(r['height'],r['width']):
                raise AcquisitionError('Camera returned no valid frame or changed resolution')
            sequence+=1
            if request=='frame':
                pipe.send(('frame',(sequence,received,pixels)))
    except (BrokenPipeError, EOFError):
        pass
    except BaseException as exc:
        try: pipe.send(('error',f'{type(exc).__name__}: {exc}'))
        except (OSError,EOFError): pass
    finally:
        try:
            if cap is not None: cap.release()
        finally:
            pipe.close()
            signal.signal(signal.SIGINT, previous_sigint)


class USBCamera:
    def __init__(self,camera,settings,*,generation=1,timeout=15,worker=_worker):
        self.generation=generation
        self.broken=False
        ctx=mp.get_context('spawn')
        self.pipe,child=ctx.Pipe()
        self.process=ctx.Process(target=worker,args=(child,camera,settings),name='usb-camera-acquisition',daemon=True)
        self.process.start()
        child.close()
        try: self.info=self._receive('ready',time.perf_counter()+timeout)
        except BaseException:
            self.close()
            raise
    def _receive(self,kind,deadline):
        if not self.pipe.poll(max(0,deadline-time.perf_counter())):
            self.broken=True
            raise AcquisitionError(f'USB camera operation timed out (waiting for {kind})')
        try: tag,data=self.pipe.recv()
        except (EOFError,OSError) as exc: raise AcquisitionError('USB camera process disconnected') from exc
        if tag=='control_fatal':
            from camera_shared.backends.usb.controls import ControlFatal
            self.broken=True
            raise ControlFatal(data)
        if tag!=kind:
            if tag!='readback_error': self.broken=True
            raise AcquisitionError(str(data))
        return data
    def get(self,*,deadline):
        if self.broken: raise AcquisitionError('USB connection requires reopening after timeout/disconnection')
        try: self.pipe.send('frame')
        except (OSError,EOFError) as exc: raise AcquisitionError('USB camera disconnected') from exc
        seq,received,pixels=self._receive('frame',deadline)
        return (self.generation,seq),received,pixels
    def change(self,action,value,*,deadline):
        if self.broken:raise AcquisitionError('USB connection requires reopening')
        self.pipe.send(dict(action='control',control=action,value=value))
        return self._receive('control',deadline)
    def readback(self,*,deadline):
        if self.broken: raise AcquisitionError('USB connection requires reopening')
        self.pipe.send('readback')
        return self._receive('readback',deadline)
    def close(self):
        if self.process.is_alive():
            try: self.pipe.send('close')
            except (OSError,EOFError): pass
            self.process.join(.3)
            if self.process.is_alive():
                self.process.terminate()
                self.process.join(1)
            if self.process.is_alive():
                self.process.kill()
                self.process.join(1)
        self.pipe.close()
        if self.process.is_alive():
            raise AcquisitionError('Camera process could not be stopped; refusing another open')
