"""Non-blocking preview: borrowed callbacks -> one owned latest frame.

Control writes and asynchronous AF completion run outside Picamera2 callbacks.
The existing ROI camera supplies limits, control conversion and tolerances;
preview verification is observed over time instead of gating frame delivery.
"""
from collections import deque
from concurrent.futures import Future, TimeoutError
from copy import deepcopy
import math
import queue
import threading
import time
import numpy as np
from preview_deps import rc
from preview_geometry import rectangle


def select_mode(modes, *, size=None, fps=None, min_fps=30., strict=False, index=None, centered=None, maximum=False):
    choices = [(i,m) for i,m in enumerate(modes) if 'size' in m and 'bit_depth' in m and rc._finite(m.get('fps')) and m['fps']>0]
    if index is not None:
        choices = [(i,m) for i,m in choices if i == index]
    required = size or centered
    if required:
        choices = [(i,m) for i,m in choices if all(a>=b for a,b in zip(m['size'],required))]
    if not choices:
        raise ValueError('no sensor mode fits the requested index/resolution/ROI')
    if maximum:
        largest = max(m['size'][0]*m['size'][1] for _,m in choices)
        choices = [(i,m) for i,m in choices if m['size'][0]*m['size'][1] == largest]
    target = fps if fps is not None else max(30.,min_fps)
    adequate = [(i,m) for i,m in choices if m['fps'] >= max(target,min_fps)]
    warnings = []
    if adequate:
        choices = adequate
    else:
        if strict:
            raise ValueError(f'no selected mode meets requested FPS {target:g} and minimum {min_fps:g}')
        best = max(m['fps'] for _,m in choices)
        choices = [(i,m) for i,m in choices if m['fps'] == best]
        warnings.append(f'FPS fallback: target {target:g}, preferred minimum {min_fps:g}; best selected mode advertises {best:g}')
    # Favor full FOV among similarly usable modes; avoid largest-sensor default.
    crop_areas = [rectangle(m['crop_limits'])[2]*rectangle(m['crop_limits'])[3] for _,m in choices if m.get('crop_limits') is not None]
    max_area = max(crop_areas,default=0)
    def rank(pair):
        i,m = pair
        crop = rectangle(m['crop_limits']) if m.get('crop_limits') is not None else None
        adequate_width = m['size'][0] >= (size[0] if size else 1280)
        return (crop is not None and crop[2]*crop[3] < max_area, not adequate_width,
                m['size'][0]*m['size'][1], -m['fps'], -m['bit_depth'],i)
    selected,mode = min(choices,key=rank)
    actual_target = min(target,float(mode['fps']))
    if actual_target < target:
        warnings.append(f'requested {target:g} fps exceeds mode {selected} capability; setting {actual_target:g}, not measured FPS')
    if actual_target < min_fps:
        if strict:
            raise ValueError('requested FPS is below strict minimum FPS')
        warnings.append(f'configured FPS {actual_target:g} is below preferred minimum {min_fps:g}')
    if maximum and size is None:
        size = tuple(mode['size'])
    if size is None:
        scale = min(1.,1280/mode['size'][0])
        size = tuple(max(2,int(v*scale)//2*2) for v in mode['size'])
        if centered and any(a>b for a,b in zip(centered,size)):
            size = tuple(mode['size'])
    if centered and any(a>b for a,b in zip(centered,size)):
        raise ValueError('centered ROI exceeds requested preview resolution')
    return dict(index=selected,mode=deepcopy(mode),size=tuple(size),fps=actual_target,warnings=warnings)


class Latest:
    def __init__(self):
        self.lock = threading.Lock()
        self.packet = None
        self.sequence = 0

    def put(self, packet):
        with self.lock:
            self.sequence += 1
            self.packet = dict(packet,sequence=self.sequence)

    def get(self):
        with self.lock:
            return self.packet


class PreviewCapture(rc.PicameraCapture):
    def __init__(self, camera, *, factory=None, fps=30., min_fps=30., strict=False):
        self.target_fps,self.min_fps,self.strict = fps,min_fps,strict
        self.matches = {}
        self.deadlines = {}
        self.status = {}
        self.af_job = None
        self.af_done = threading.Event()
        self.af_deadline = None
        self.af_result = None
        self.focus_error = None
        self.epoch = time.monotonic()
        self.frames_since_change = 0
        self.input = Latest()
        self.output = Latest()
        self.commands = queue.Queue(maxsize=4)
        self.stop_event = threading.Event()
        self.worker = None
        self.error = None
        self.fps_history = deque(maxlen=60)
        self.measured_fps = None
        self.last_frame_time = None
        self.events = deque(maxlen=32)
        super().__init__(camera,factory=factory)

    def _changed(self):
        super()._changed()
        self.epoch = time.monotonic()
        self.frames_since_change = 0
        self.matches = {}
        self.deadlines = {}
        self.status = {}

    def set_exposure(self, milliseconds):
        previous_us = self.manual_us or self.metadata.get('ExposureTime', 83333) or 83333
        requested_us = None
        if milliseconds is not None:
            rc._checked(milliseconds * 1000, self.exposure_limits, 'ExposureTime (us)')
            requested_us = round(milliseconds * 1000)
        low,high = self.frame_limits
        max_fps = 1e6/low
        if self.target_fps > max_fps:
            if self.strict and max_fps < self.min_fps:
                raise ValueError('configured mode cannot meet strict minimum FPS')
            self.events.append(f'FrameDurationLimits cap requested FPS {self.target_fps:g} to {max_fps:g}')
            self.target_fps = max_fps
        if self.strict and milliseconds is not None and milliseconds*1000 > 1e6/self.min_fps:
            raise ValueError('exposure exceeds strict minimum FPS frame duration')
        minimum = max(math.ceil(low),math.ceil(1e6/self.target_fps))
        maximum = min(math.floor(high),math.floor(1e6/self.min_fps)) if self.strict else math.floor(high)
        if minimum > maximum:
            raise ValueError('FPS limits cannot be represented by camera FrameDurationLimits')
        controls = {'FrameDurationLimits': (minimum, maximum)}
        gain = self.fixed_gain
        release_coupled_gain = False
        if self.independent_exposure_gain:
            # libcamera's Auto/Manual enum values are 0 and 1 for both controls.
            controls.update(ExposureTimeMode=int(requested_us is not None), AnalogueGainMode=int(gain is not None))
            if requested_us is not None:
                controls['ExposureTime'] = requested_us
            if gain is not None:
                controls['AnalogueGain'] = gain
        else:
            if requested_us is None:
                if gain is not None or self.manual_us is not None:
                    self.events.append('This camera couples exposure and gain. Both are now automatic.')
                controls.update(AeEnable=True, ExposureTime=0, AnalogueGain=0.0)
                release_coupled_gain = True
                gain = None
            else:
                if gain is None:
                    live_gain = self.expected_gain if self.manual_us is not None else self.metadata.get('AnalogueGain')
                    gain = live_gain if rc._finite(live_gain) and live_gain >= self.gain_limits[0] else self.gain_limits[0]
                    if self.started and self.manual_us is None:
                        self.events.append(f'This camera couples exposure and gain. Manual exposure holds gain at {gain:g}x.')
                controls.update(AeEnable=False, ExposureTime=requested_us, AnalogueGain=gain)
        if gain is not None:
            rc._checked(gain, self.gain_limits, 'AnalogueGain')
        self.picam.set_controls(controls)
        if release_coupled_gain:
            self.fixed_gain = None
        self.manual_us, self.expected_gain = requested_us, gain
        self.timeout = max(5.0, 3 * max(previous_us, requested_us or 83333) / 1_000_000 + 2)
        self._changed()

    @property
    def independent_exposure_gain(self):
        return {'ExposureTimeMode', 'AnalogueGainMode'} <= self.controls.keys()

    def set_white_balance(self, automatic, red=None, blue=None, *, verify=True):
        return super().set_white_balance(automatic,red,blue,verify=False)

    def set_focus(self, method, position=None, *, verify=True, distance=None):
        if method == 'restore':
            if self.last_confirmed_focus is None:
                raise ValueError('no previous verified focus position')
            method,position = 'value',self.last_confirmed_focus
        if method in ('lock','af-lock'):
            if not self.af_supported or 'AfTrigger' not in self.controls or not self.started:
                raise ValueError('AF lock needs a running camera with AfMode, LensPosition and AfTrigger')
            self.cancel_af()
            self.focus_error = None
            self.focus_target = None
            self.focus_state = dict(supported=True,mode='auto',method='af-search',verified=False,requested_lens_position=None,af_search_success=None)
            self._changed()
            self.af_done.clear()
            self.af_job = self.picam.autofocus_cycle(wait=False,signal_function=lambda job:self.af_done.set())
            self.af_deadline = time.monotonic()+max(30.,4*self.timeout)
            return
        # Validate before cancelling any active AF operation.
        target = distance['lens_position'] if distance is not None else position
        if method in ('value','raw','distance'):
            rc._checked(target,rc._bounds(self.controls,'LensPosition'),'LensPosition')
        self.cancel_af()
        super().set_focus(method,position,verify=False,distance=distance)
        self.focus_error = None

    def cancel_af(self):
        if self.af_job is not None:
            self.picam.cancel_all_and_flush()
            self.af_job = None
        self.af_result = None
        self.af_deadline = None

    def poll_af(self, metadata, fresh):
        if self.af_job is None:
            return
        if time.monotonic() > self.af_deadline:
            self.cancel_af()
            self.focus_error = 'AutofocusCycle timeout; focus NOT locked'
            self.focus_state.update(verified=False,af_search_success=False)
            return
        if not self.af_done.is_set():
            return
        if self.af_result is None:
            try:
                self.af_result = bool(self.picam.wait(self.af_job,timeout=0))
            except TimeoutError:
                return
            except Exception as exc:
                self.cancel_af()
                self.focus_error = f'AutofocusCycle failed: {exc}'
                self.focus_state.update(verified=False,af_search_success=False)
                return
        if not self.af_result:
            self.cancel_af()
            self.focus_error = 'AutofocusCycle reported failure; focus NOT locked'
            self.focus_state.update(verified=False,af_search_success=False)
            return
        from libcamera import controls
        if not fresh or metadata.get('AfState') != controls.AfStateEnum.Focused:
            return
        target = metadata.get('LensPosition')
        try:
            rc._checked(target,rc._bounds(self.controls,'LensPosition'),'AF LensPosition readback')
            self.af_job = None
            self.af_result = None
            self.af_deadline = None
            super().set_focus('value',target,verify=False)
            self.focus_state.update(method='af-lock',af_search_success=True,requested_lens_position=None)
        except (ValueError,RuntimeError,TypeError) as exc:
            self.cancel_af()
            self.focus_error = str(exc)
            self.focus_state.update(verified=False,af_search_success=False)

    def callback(self, request):
        # Borrowed request: Picamera2 owns/releases it after this callback.
        # Copy here; no request, camera buffer, control write or blocking wait
        # escapes into the GUI. Never call request.release() on this borrow.
        try:
            metadata = dict(request.get_metadata())
            frame = request.make_array('main').copy()
            w,h = self.resolution
            if frame.shape != (h,w,3) or frame.dtype != np.uint8:
                raise ValueError('invalid RGB888/BGR preview frame geometry')
            self.input.put(dict(frame=frame,metadata=metadata,received=time.monotonic()))
        except Exception as exc:
            self.error = 'Preview callback: '+str(exc)

    def verification_budget(self, metadata):
        # A request timeout is not the total settling time: warmup plus three
        # confirmations can take many seconds at long exposure/frame duration.
        durations = [self.manual_us or 0, metadata.get('ExposureTime'), metadata.get('FrameDuration')]
        longest = max((v for v in durations if rc._finite(v) and v > 0), default=0)/1e6
        return max(5., 3*self.timeout, 8*longest+2.)

    def observe(self, packet):
        metadata = packet['metadata']
        timestamp = metadata.get('SensorTimestamp')
        fresh = rc._finite(timestamp) and timestamp > 0 and (self.last_timestamp is None or timestamp > self.last_timestamp)
        if not rc._finite(timestamp) or timestamp <= 0:
            # Missing readback must not gate the first usable image. Its
            # freshness cannot be sensor-verified; never advance confirmations.
            self.metadata = deepcopy(metadata)
            self.last_frame_time = packet['received']
            self.focus_state['verified'] = False
            self.wb_state['verified'] = False
            self.matches = {}
            state = 'ERROR' if time.monotonic()>self.epoch+self.verification_budget(metadata) else 'SETTLING'
            self.status = {c['name']: (state if c['required'] else ('AUTO' if c.get('mode')=='auto' else 'UNAVAILABLE')) for c in self._control_checks(metadata) if c['name'] in ('ExposureTime','AnalogueGain','ColourGains','LensPosition')}
            if self.focus_error:
                self.status['LensPosition'] = 'ERROR'
            self.last_verification = {'checks': [rc._check('SensorTimestamp','valid timestamp',timestamp,None,False,'missing readback; image displayed without verification')]}
            record = self._snapshot()
            record.update(status=deepcopy(self.status),measured_fps=None,focus_error=self.focus_error)
            return dict(packet,record=record)
        if not fresh:
            self.events.append('Rejected stale/missing SensorTimestamp; no frame/readback publication')
            return None
        self.last_timestamp = timestamp
        self.last_frame_time = packet['received']
        self.metadata = deepcopy(metadata)
        self.last_observed_metadata = self.metadata
        self._observe_temperature(metadata)
        exposure = metadata.get('ExposureTime')
        post = self.flush is None or (rc._finite(exposure) and exposure > 0 and timestamp-exposure*1000 >= self.flush)
        self.poll_af(metadata,post)
        # poll_af may just have changed manual controls; recompute freshness.
        post = self.flush is None or (rc._finite(exposure) and exposure > 0 and timestamp-exposure*1000 >= self.flush)
        self.frames_since_change += 1
        checks = self._control_checks(metadata)
        checks += [rc._check('ExposureStartAfterControls',self.flush,timestamp-exposure*1000 if rc._finite(exposure) else None,
                            {'absolute':0},post,'post-control frame' if post else 'pre-control frame or missing exposure'),
                   rc._check('PipelineWarmup',3,self.frames_since_change-1,{'absolute':0},self.frames_since_change>3,'preview displayed while pipeline settles')]
        now = time.monotonic()
        for check in checks:
            name = check['name']
            if name not in ('ExposureTime','AnalogueGain','ColourGains','LensPosition'):
                continue
            if not check['required']:
                self.status[name] = 'AUTO' if check.get('mode') == 'auto' else 'UNAVAILABLE'
                continue
            valid = check['passed'] and post and self.frames_since_change>3
            previous = self.status.get(name)
            if previous == 'VERIFIED' and not valid:
                self.deadlines[name] = now+self.verification_budget(metadata)
            self.matches[name] = self.matches.get(name,0)+1 if valid else 0
            deadline = self.deadlines.setdefault(name,self.epoch+self.verification_budget(metadata))
            self.status[name] = 'VERIFIED' if self.matches[name]>=3 else ('ERROR' if now>deadline else 'SETTLING')
        self.focus_state['verified'] = self.focus_target is not None and self.status.get('LensPosition') == 'VERIFIED'
        self.wb_state['verified'] = self.wb_gains is not None and self.status.get('ColourGains') == 'VERIFIED'
        if self.focus_state['verified']:
            self.last_confirmed_focus = float(metadata['LensPosition'])
        if self.af_job is not None:
            self.status['LensPosition'] = 'SETTLING'
        if self.focus_error:
            self.status['LensPosition'] = 'ERROR'
            self.focus_state['verified'] = False
        self.last_verification = dict(checks=checks,status=deepcopy(self.status),consecutive_matches=deepcopy(self.matches),
                                      policy='asynchronous; three fresh matches; time deadline; no 16-frame cutoff')
        self.fps_history.append((timestamp,packet['sequence']))
        if len(self.fps_history)>1:
            first,last = self.fps_history[0],self.fps_history[-1]
            self.measured_fps = (last[1]-first[1])*1e9/(last[0]-first[0])
        record = self._snapshot()
        record.update(status=deepcopy(self.status),measured_fps=self.measured_fps,focus_error=self.focus_error)
        return dict(packet,record=record)

    def submit(self, name, *args):
        future = Future()
        try:
            self.commands.put_nowait((name,args,future))
        except queue.Full:
            future.set_exception(RuntimeError('control queue full; retry'))
        return future

    def apply(self, name, args):
        if name == 'focus':
            method,value = args
            if method == 'distance':
                self.set_focus(method,distance=value)
            else:
                self.set_focus(method,value)
        elif name == 'wb':
            self.set_white_balance(*args)
        elif name == 'exposure':
            self.set_exposure(*args)
        elif name == 'gain':
            gain, = args
            if not self.independent_exposure_gain and (gain is None) != (self.manual_us is None):
                raise ValueError('This camera couples automatic exposure and gain. Select a manual exposure first '
                                 'or press 0 to return both controls to automatic.')
            old = self.fixed_gain
            self.fixed_gain = gain
            try:
                self.set_exposure(None if self.manual_us is None else self.manual_us / 1000)
            except Exception:
                self.fixed_gain = old
                raise
        elif name == 'step':
            old = self.manual_us if self.manual_us is not None else self.metadata.get('ExposureTime')
            if not rc._finite(old):
                raise ValueError('no exposure readback available')
            lo,hi = self.exposure_limits
            value = min(math.floor(hi),max(math.ceil(lo),round(old*2**(args[0]/3))))
            self.set_exposure(value/1000)
        else:
            raise ValueError('unknown command')

    def pump(self):
        try:
            name,args,future = self.commands.get_nowait()
        except queue.Empty:
            pass
        else:
            try:
                self.apply(name,args)
                future.set_result(True)
            except Exception as exc:
                self.events.append(f'ERROR {name}: {exc}')
                if name == 'focus':
                    self.focus_error = str(exc)
                    self.focus_state['verified'] = False
                future.set_exception(exc)
        packet = self.input.get()
        if packet and packet['sequence'] != getattr(self,'seen_sequence',None):
            self.seen_sequence = packet['sequence']
            accepted = self.observe(packet)
            if accepted:
                self.output.put(accepted)
        elif self.af_job is not None and self.af_deadline is not None and time.monotonic()>self.af_deadline:
            self.poll_af(self.metadata,False)

    def start(self):
        self.picam.post_callback = self.callback
        self.picam.start(show_preview=False)
        self.started = True
        def work():
            try:
                while not self.stop_event.wait(.002):
                    self.pump()
            except Exception as exc:
                self.error = 'Control worker: '+str(exc)
        self.worker = threading.Thread(target=work,name='rpi-preview-controls')
        self.worker.start()

    def release(self):
        if self.closed:
            return
        self.stop_event.set()
        if self.worker:
            self.worker.join()
        self.picam.post_callback = None
        try:
            super().release()
        finally:
            while not self.commands.empty():
                _,_,future = self.commands.get_nowait()
                future.set_exception(RuntimeError('preview closed'))
