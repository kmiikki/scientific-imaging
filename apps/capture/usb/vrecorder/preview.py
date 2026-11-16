"""Same-stream bounded preview; OpenCV never opens a camera."""
import ctypes
import multiprocessing as mp
import os
from pathlib import Path
import re
import select
import threading
import time
def dimensions(width, height, display_width=640):
    return display_width, max(1,round(height * display_width / width))


def command(args, directory, preview_fd=None):
    argv = ['ffmpeg','-hide_banner','-n','-nostats','-loglevel','info',
            '-progress','pipe:1','-benchmark','-copyts','-start_at_zero']
    if getattr(args,'synthetic',False):
        argv += ['-re','-f','lavfi','-i',f'testsrc2=size={args.width}x{args.height}:rate={args.fps}']
    else:
        argv += ['-f','v4l2','-timestamps','default','-input_format',getattr(args,'input_format','mjpeg'),
                 '-video_size',f'{args.width}x{args.height}','-framerate',str(args.fps),'-i',args.device]
    if preview_fd is not None:
        w,h = (args.width,args.height) if getattr(args,'source_preview',False) else dimensions(args.width,args.height)
        # Recorder has no fps/select/setpts filter. Decimation precedes preview scaling.
        preview_fps=getattr(args,'preview_fps',10)
        early=f"select='isnan(prev_selected_t)+gte(t-prev_selected_t,{1/preview_fps:.12g})'"
        order=getattr(args,'preview_order','early')
        filters=f'{early},scale={w}:{h},format=bgr24'
        if order=='late':filters=f'scale={w}:{h},format=bgr24,{early}'
        if order=='fps':filters=f'fps={preview_fps},scale={w}:{h},format=bgr24'
        # In session mode scale has identical source dimensions: color conversion,
        # no spatial downsample. ROI crop precedes the actual GUI display resize.
        graph = '[0:v:0]split=2[record][p];[p]'+filters+'[preview]'
        argv += ['-filter_complex',graph,'-map','[record]']
    else:
        argv += ['-map','0:v:0']
    argv += ['-an','-c:v','ffv1','-level','3','-fps_mode','passthrough',
             '-enc_time_base','1:1000000','-t',str(args.duration),'-f','matroska',str(directory/'capture.mkv')]
    if preview_fd is not None:
        # Tee is used ONLY on the already scaled preview output, for onfail=ignore.
        # Its FIFO isolates a blocking pipe writer; packet drops never affect recorder.
        destination = ("[onfail=ignore:use_fifo=1:f=rawvideo:"
                       "fifo_options=queue_size=2\\\\:drop_pkts_on_overflow=1]"
                       f"pipe:{preview_fd}|[f=null:use_fifo=0]discard")
        argv += ['-map','[preview]','-an','-c:v','rawvideo','-pix_fmt','bgr24',
                 '-fps_mode','passthrough','-t',str(args.duration),
                 '-stats_enc_post',str(directory/'preview-encoded.txt'),
                 '-stats_enc_post_fmt','{n} {pts} {tb}', '-f','tee',destination]
    return argv


class GuiStop:
    """Crash-safe advisory stop flag; never acquire a lock owned by GUI."""
    def __init__(self,ctx):self.flag=ctx.RawValue(ctypes.c_bool,False)
    def set(self):self.flag.value=True
    def is_set(self):return self.flag.value
    def wait(self,timeout=None):
        deadline=None if timeout is None else time.monotonic()+timeout
        while not self.is_set():
            if deadline is not None and time.monotonic()>=deadline:return False
            time.sleep(.005 if deadline is None else min(.005,max(0,deadline-time.monotonic())))
        return True


class LatestFrame:
    """One fixed allocation shared with GUI; publication never waits for GUI."""
    def __init__(self, size, ctx=None):
        ctx = ctx or mp.get_context('spawn')
        self.size = size
        self.data = ctx.RawArray(ctypes.c_ubyte,size)
        self.lock = ctx.Lock()
        self.generation = ctx.RawValue(ctypes.c_ulonglong,0)
        self.consumed = ctx.RawValue(ctypes.c_ulonglong,0)
        self.displayed = ctx.RawValue(ctypes.c_ulonglong,0)
        self.closed = ctx.RawValue(ctypes.c_bool,False)
        self.overwritten = 0
        self.publish_dropped = 0

    def publish(self, frame):
        if len(frame) != self.size:
            raise ValueError('incomplete raw frame')
        if not self.lock.acquire(False):
            self.publish_dropped += 1
            return False
        try:
            if self.generation.value > self.consumed.value:
                self.overwritten += 1
            memoryview(self.data).cast('B')[:] = frame
            self.generation.value += 1
            return True
        finally:
            self.lock.release()

    def newest(self, previous):
        if not self.lock.acquire(False):
            return previous, None
        try:
            generation = self.generation.value
            if generation == previous:
                return previous, None
            frame = bytes(memoryview(self.data).cast('B'))
            self.consumed.value = generation
            return generation, frame
        finally:
            self.lock.release()


class RawReader:
    """Partial reads accumulate to complete frames; at most frame + 64 KiB."""
    def __init__(self, fd, slot, stop, *, fault='none', fault_after=2,publish_enabled=None,view=None,display_width=640):
        self.fd,self.slot,self.stop = fd,slot,stop
        self.fault,self.fault_after = fault,fault_after
        self.frames=0;self.bytes=0;self.partial_at_eof=0;self.error=None
        self.max_buffer=0;self.done=threading.Event();self.fault_injected=False
        self.publish_enabled=publish_enabled

    def run(self):
        buffer=bytearray();began=None
        try:
            while not self.stop.is_set():
                if self.fault != 'none' and began is not None and time.monotonic()-began >= self.fault_after and not self.fault_injected:
                    self.fault_injected=True
                    if self.fault=='failure':
                        raise OSError('injected preview reader failure; close transport')
                    if self.fault=='pause':
                        self.stop.wait(2)  # exercise FIFO overflow, then resume at exact byte boundary
                if not select.select([self.fd],[],[],.05)[0]:
                    continue
                chunk=os.read(self.fd,65536)
                if not chunk:
                    self.partial_at_eof=len(buffer)
                    if buffer: self.error='truncated raw frame at EOF'
                    break
                self.bytes += len(chunk);buffer.extend(chunk)
                self.max_buffer=max(self.max_buffer,len(buffer))
                while len(buffer)>=self.slot.size:
                    frame=bytes(buffer[:self.slot.size]);del buffer[:self.slot.size]
                    self.frames+=1
                    if began is None:began=time.monotonic()
                    if self.publish_enabled is None or self.publish_enabled.value:self.slot.publish(frame)
        except (OSError,ValueError) as exc:
            self.error=str(exc)
        finally:
            os.close(self.fd)
            self.done.set()


def display_due(now, previous, fps):
    return fps is None or now-previous>=1/fps


def gui_worker(slot, width, height, stop, policy, gui, delay, fault_after, status, cpu=None,enabled=None,view=None,display_width=640,display_fps=None):
    # Spawned process inherits no camera/FFmpeg pipe fd. Only fixed-size shared slot.
    import numpy as np
    cv=None;generation=0;began=None;cpu_start=time.process_time();window_open=False;last_display=float("-inf")
    try:
        if gui:
            import cv2 as cv
            cv.namedWindow('vrecorder preview',cv.WINDOW_NORMAL)
            window_open=True
        while not stop.is_set():
            if enabled is not None and not enabled.value:
                if cv is not None and window_open:
                    cv.destroyWindow('vrecorder preview');window_open=False
                stop.wait(.02)
                continue
            if cv is not None and not window_open:
                cv.namedWindow('vrecorder preview',cv.WINDOW_NORMAL);window_open=True;began=None
            if began is not None and time.monotonic()-began>=fault_after:
                if policy=='stalled':
                    stop.wait()  # permanently stopped consumer; reader/recorder remain alive
                    break
                if policy=='closed':
                    slot.closed.value=True
                    break
            # Throttle before slot copy/crop/resize. Reader continues draining.
            now=time.monotonic()
            fps=display_fps.value if hasattr(display_fps,'value') else display_fps
            due=display_due(now,last_display,fps)
            if due:generation,frame=slot.newest(generation)
            else:frame=None
            if frame is not None:
                last_display=now
                if began is None:began=time.monotonic()
                image=np.frombuffer(frame,dtype=np.uint8).reshape(height,width,3)
                if view is not None:
                    from .spatial import preview_pixels
                    try:image=preview_pixels(image,view.snapshot())
                    except ValueError:continue
                    if cv is not None:
                        from camera_shared.preview_controls import dimensions as display_dimensions
                        try:dw,dh=display_dimensions(image.shape[1],image.shape[0],display_width.value if hasattr(display_width,'value') else display_width)
                        except ValueError as exc:
                            print(f'Preview unavailable: {exc}; recording continues',flush=True)
                            slot.closed.value=True;break
                        image=cv.resize(image,(dw,dh),interpolation=cv.INTER_AREA)
                if cv is not None:cv.imshow('vrecorder preview',image)
                # Headless samples count as consumed, never as displayed.
                if gui:slot.displayed.value += 1
                if hasattr(status,'get_lock'):
                    with status.get_lock():status.value += 1
                else:status.value += 1  # GUI is the sole writer; diagnostics only.
            if cv is not None:
                key=cv.waitKey(1)&255
                # GTK may return -1 for unsupported WND_PROP_VISIBLE, and a
                # newly created window need not be visible before first imshow.
                closed = False
                if began is not None:
                    try:
                        closed = cv.getWindowProperty('vrecorder preview',cv.WND_PROP_AUTOSIZE)<0
                    except Exception:
                        closed = True
                if key in (27,ord('q')) or closed:
                    slot.closed.value=True
                    break
            stop.wait(delay if policy=='slow' else .005)
    finally:
        if cv is not None:
            try:cv.destroyAllWindows()
            except Exception:pass
        if cpu is not None:cpu.value=time.process_time()-cpu_start


def rss_kib(pid):
    try:
        match=re.search(r'^VmRSS:\s+(\d+)',Path(f'/proc/{pid}/status').read_text(),re.M)
        return int(match[1]) if match else 0
    except OSError:return 0


def descendants(pid):
    result=[]
    try:
        children=Path(f'/proc/{pid}/task/{pid}/children').read_text().split()
    except OSError:return result
    for child in children:
        result.append(int(child));result.extend(descendants(int(child)))
    return result

