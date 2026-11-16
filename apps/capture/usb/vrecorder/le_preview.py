"""Windows-compatible FOV transport/display. No camera handle enters the GUI."""
import multiprocessing as mp
from pathlib import Path
import tempfile
import threading
import time

from camera_shared.preview_controls import dimensions, rate
from .preview import LatestFrame, GuiStop
from .le_process import spawn, shutdown


def preview_filter(width, height, fps):
    # Selection precedes scaling; it never creates a new timestamp grid.
    return (f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{1/fps:.12g})',"
            f'scale={width}:{height},format=bgr24')


def preview_output(duration=None):
    # ONLY the preview writer has a bounded drop-enabled FIFO. Null slave keeps
    # tee alive after a pipe failure. Raw frames are packed BGR24, no row padding.
    destination = ('[onfail=ignore:use_fifo=1:f=rawvideo:'
                   'fifo_options=queue_size=2\\\\:drop_pkts_on_overflow=1]'
                   'pipe:1|[f=null:use_fifo=0]discard')
    argv = ['-map', '[preview]', '-an', '-c:v', 'rawvideo', '-threads', '1',
            '-pix_fmt', 'bgr24', '-fps_mode', 'passthrough']
    if duration is not None:
        argv += ['-t', str(duration)]
    return argv + ['-f', 'tee', destination]


def idle_command(ffmpeg, source, config):
    graph='[0:v:0]'+preview_filter(config['width'],config['height'],config['fps'])+'[preview]'
    return [str(ffmpeg),'-hide_banner','-nostats','-loglevel','warning',
            '-filter_complex_threads','1',*source,'-filter_complex',graph,*preview_output()]


class RawReceiver:
    """Blocking Windows pipe reads, bounded to one frame; no select/pass_fds."""
    def __init__(self, pipe, slot):
        self.pipe, self.slot = pipe, slot
        self.stop = threading.Event()
        self.done = threading.Event()
        self.frames = self.partial_at_eof = self.max_buffer = 0
        self.error = None

    def run(self):
        buffer = bytearray()
        try:
            while not self.stop.is_set():
                read = getattr(self.pipe, 'read1', self.pipe.read)
                chunk = read(min(65536, self.slot.size-len(buffer)))
                if not chunk:
                    self.partial_at_eof = len(buffer)
                    if buffer:self.error = 'Truncated raw preview frame at EOF'
                    break
                buffer.extend(chunk)
                self.max_buffer = max(self.max_buffer,len(buffer))
                if len(buffer)==self.slot.size:
                    self.slot.publish(bytes(buffer))  # nonblocking; GUI may be dead
                    self.frames += 1
                    buffer.clear()
        except Exception as exc:
            self.error = str(exc)
        finally:
            try:self.pipe.close()  # onfail=ignore isolates a failed preview channel
            except OSError as exc:self.error = self.error or str(exc)
            finally:self.done.set()


def gui_loop(slot, source_w, source_h, controls, roi, stop, outcome):
    """Isolated HighGUI process. Never receives a camera/FFmpeg pipe handle."""
    import numpy as np
    import cv2 as cv
    from camera_shared.camera_preview import PreviewWindow
    window=None;generation=0;previous=float('-inf')
    try:
        while not stop.is_set():
            if not controls[0]:
                if window:window.close();window=None
                stop.wait(.02);continue
            if window is None:window=PreviewWindow('vrecorder LE preview')
            now=time.monotonic()
            if now-previous>=1/controls[2]:
                generation,frame=slot.newest(generation)
                if frame is not None:
                    previous=now
                    image=np.frombuffer(frame,np.uint8).reshape(source_h,source_w,3)
                    # Overlay is display-only; shared pixels are never modified.
                    if roi[2]>0 and roi[3]>0:
                        image=image.copy()
                        x,y,w,h=roi
                        cv.rectangle(image,(x,y),(x+w-1,y+h-1),(0,255,0),1)
                    window.display_width=int(controls[1]);window.show(image)
                    slot.displayed.value+=1
            key=cv.waitKey(1)&255
            if key in (27,ord('q')) or window.is_closed():
                outcome.value=1;break  # GUI closes; raw receiver keeps draining
            stop.wait(.005)
    except Exception:
        outcome.value=2  # degraded GUI; saving is independent
    finally:
        if window:
            try:window.close()
            except Exception:pass


class Preview:
    """Calling-thread lifecycle; FFmpeg idle owner and separate GUI consumer."""
    def __init__(self, mode, *, enabled=False, width=640, fps=10, headless=False):
        self.mode=mode;self.enabled=bool(enabled);self.headless=headless
        self.display_width,self.transport_height=dimensions(mode.width,mode.height,width)
        self.fps=rate(fps);self.transport_width=self.display_width;self.ceiling=self.fps
        self.ctx=mp.get_context('spawn')
        self.slot=None;self.receiver=None;self.receiver_thread=None
        self.gui=None;self.gui_stop=None;self.outcome=None;self.controls=None;self.roi=None
        self.idle_process=self.idle_job=None;self.idle_threads=[];self.idle_temp=None
        self.error=None;self.channel='none';self.closing=False;self.idle_started=None
        self.idle_error=None;self.last_receiver=None
        self.diagnostics={'messages':0,'examples':[]}

    def config(self):
        return dict(width=self.transport_width,height=self.transport_height,fps=self.ceiling)

    def _new_display(self, config, spatial):
        self.stop_display()
        self.slot=LatestFrame(config['width']*config['height']*3,self.ctx)
        self.controls=self.ctx.RawArray('d',[self.enabled,self.display_width,self.fps])
        self.roi=self.ctx.RawArray('q',4)
        self.update_roi(spatial)
        self.gui_stop=GuiStop(self.ctx);self.outcome=self.ctx.RawValue('i',0)
        if not self.headless:
            self.gui=self.ctx.Process(target=gui_loop,args=(self.slot,config['width'],config['height'],self.controls,self.roi,self.gui_stop,self.outcome))
            self.gui.start()

    def update_roi(self,spatial):
        if self.roi is None:return
        rect=spatial.get('crop_bounds') or (0,0,0,0)
        sx,sy=self.transport_width/self.mode.width,self.transport_height/self.mode.height
        # Only optional display outline coordinates are scaled.
        self.roi[:]=[round(rect[0]*sx),round(rect[1]*sy),round(rect[2]*sx),round(rect[3]*sy)]

    def attach(self, pipe, config, spatial, *, channel='recording'):
        self.error=None;self.channel=channel
        self.diagnostics={'messages':0,'examples':[]}
        try:self._new_display(config,spatial)
        except Exception as exc:
            self.error='GUI startup failed: '+str(exc)
            # Transport must still drain even if GUI launch failed.
            if self.slot is None:self.slot=LatestFrame(config['width']*config['height']*3,self.ctx)
        self.receiver=RawReceiver(pipe,self.slot)
        self.receiver_thread=threading.Thread(target=self.receiver.run,daemon=True)
        self.receiver_thread.start()

    def stop_display(self):
        if self.gui_stop:self.gui_stop.set()
        if self.gui:
            self.gui.join(1)
            if self.gui.is_alive():
                self.gui.terminate();self.gui.join(1)
            if self.gui.is_alive():
                self.gui.kill();self.gui.join(1)
            if self.gui.is_alive():raise RuntimeError('Preview GUI did not exit within cleanup budget')
            self.gui.close();self.gui=None

    def detach(self):
        # Called AFTER owner exit: a blocking read will have received EOF.
        if self.receiver:
            self.receiver.stop.set()
            self.receiver_thread.join(3)
            if self.receiver_thread.is_alive():raise RuntimeError('Preview receiver did not exit after owner release')
            self.last_receiver=self._receiver_status()
            self.error=self.receiver.error or self.error
        self.stop_display()
        self.receiver=self.receiver_thread=None;self.channel='none'

    def start_idle(self, ffmpeg, source, spatial):
        if not self.enabled or self.closing or self.idle_process:return
        self.idle_temp=tempfile.TemporaryDirectory(prefix='vrecorder-le-preview-')
        self.idle_error=None;self.idle_started=time.monotonic()
        try:
            self.idle_process,self.idle_job=spawn(idle_command(ffmpeg,source,self.config()))
            def diagnostics():
                with (Path(self.idle_temp.name)/'idle.log').open('wb') as log:
                    while chunk:=self.idle_process.stderr.read1(4096):log.write(chunk)
            self.idle_threads=[threading.Thread(target=diagnostics,daemon=True)]
            for thread in self.idle_threads:thread.start()
            self.attach(self.idle_process.stdout,self.config(),spatial,channel='idle')
        except Exception as exc:
            self.error='Idle preview failed: '+str(exc)
            self.stop_idle()

    def stop_idle(self):
        if self.idle_process:
            process=self.idle_process
            shutdown(process)
            if process.poll() is None:raise RuntimeError('Idle preview owner not reaped; recording blocked')
            if self.idle_job:self.idle_job.close();self.idle_job=None
            for thread in self.idle_threads:thread.join(3)
            if any(t.is_alive() for t in self.idle_threads):raise RuntimeError('Idle diagnostics did not exit; recording blocked')
            self.detach()
            process.stdin.close();process.stderr.close()
            if not process.stdout.closed:process.stdout.close()
            self.idle_process=None;self.idle_threads=[]
        if self.idle_temp:self.idle_temp.cleanup();self.idle_temp=None

    def observe_diagnostic(self,line):
        # This LE graph uses tee/FIFO ONLY on preview, never the recorder.
        if line.startswith(('[fifo @', '[tee @')):
            self.diagnostics['messages']+=1
            if len(self.diagnostics['examples'])<20:self.diagnostics['examples'].append(line[:2000])
            return True
        return False

    def check(self):
        if self.gui and not self.gui.is_alive() and not self.outcome.value:
            self.error=f'GUI exited unexpectedly (code {self.gui.exitcode}); recording continues'
        if self.outcome and self.outcome.value:
            self.error='GUI closed' if self.outcome.value==1 else 'GUI failed; recording continues'
        if self.receiver and self.receiver.error:self.error=self.receiver.error
        if self.idle_process:
            if self.idle_process.poll() is not None or (time.monotonic()-self.idle_started>15 and not self.receiver.frames):
                self.error='Idle preview source ended or delivered no frame'
                self.stop_idle()

    def set_enabled(self, value, *, active, branch_available):
        if value and active and not branch_available:
            self.enabled=True
            return 'Preview on selected for next recording; current recording has no preview branch'
        self.enabled=value
        if value and active and self.receiver and self.receiver.done.is_set() and self.receiver.error:
            return 'Preview transport failed; retry preview in the next recording'
        if value and self.gui and not self.gui.is_alive():
            self.stop_display()
            self.error=self.receiver.error if self.receiver else None
        if self.controls:self.controls[0]=value
        if not value:self.stop_display()
        elif active and branch_available and self.slot and not self.headless and self.gui is None:
            self.gui_stop=GuiStop(self.ctx);self.outcome=self.ctx.RawValue('i',0)
            self.gui=self.ctx.Process(target=gui_loop,args=(self.slot,self.transport_width,self.transport_height,self.controls,self.roi,self.gui_stop,self.outcome))
            self.gui.start()
        return None

    def set_width(self,value):
        width,_=dimensions(self.mode.width,self.mode.height,value)
        self.display_width=width
        if self.controls:self.controls[1]=width

    def set_fps(self,value):
        self.fps=rate(value,self.ceiling)
        if self.controls:self.controls[2]=self.fps

    def _receiver_status(self):
        r=self.receiver
        return dict(frames=r.frames,partial_at_eof=r.partial_at_eof,max_buffer=r.max_buffer,error=r.error) if r else None

    def status(self):
        return dict(requested_enabled=self.enabled,effective_view='fov',headless=self.headless,
                    gui_present=bool(self.gui and self.gui.is_alive()),display_width=self.display_width,
                    target_fps=self.fps,transport=self.config(),channel=self.channel,
                    state='degraded' if self.error else self.channel if self.enabled and self.channel!='none' else 'not-attached' if self.enabled else 'off',error=self.error,
                    diagnostics=dict(messages=self.diagnostics['messages'], examples=list(self.diagnostics['examples'])),
                    receiver=self._receiver_status() or self.last_receiver,
                    displayed_frames=self.slot.displayed.value if self.slot else 0,
                    overwritten=self.slot.overwritten if self.slot else 0,
                    publish_dropped=self.slot.publish_dropped if self.slot else 0,
                    overlay='display-only ROI outline when configured')

    def close(self):
        self.closing=True
        self.stop_idle()
        self.stop_display()
