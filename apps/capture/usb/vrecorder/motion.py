"""One bounded analysis worker; never calls Coordinator, Session or a camera.

Full-source gray transport decimates before conversion. Worker crops/resizes using
source coordinates, independently of GUI, recording geometry and preview cadence.
"""
from collections import deque
import threading
import time
from camera_shared.motion import MotionProducer


class MotionWorker:
    def __init__(self,resources,clock=time.monotonic_ns):
        self.clock=clock;self.producer=MotionProducer(resources);self.lock=threading.Lock()
        self.outputs=deque();self.error=None;self.slot=None;self.reader=None;self.width=0;self.height=0
        self.token=0;self.previous=0;self.stop_event=threading.Event();self.thread=None
        self.frames=0;self.skipped=0;self.max_pending=0;self.retired_analysis=0

    def attach(self,slot,reader,width,height):
        with self.lock:
            self.slot=slot;self.reader=reader;self.width=width;self.height=height
            self.previous=slot.generation.value;self.token+=1
            self.producer.detectors={k:type(d)(d.config) for k,d in self.producer.detectors.items()}
        if self.thread is None or not self.thread.is_alive():
            self.thread=threading.Thread(target=self.run,name='vrecorder-motion',daemon=True);self.thread.start()

    def arm(self,binding,triggers):
        with self.lock:
            old=self.producer.binding;self.producer.arm(binding,triggers)
            if old!=self.producer.binding:
                self.token+=1;self.previous=self.slot.generation.value if self.slot else 0
    def disarm(self):
        with self.lock:
            if self.producer.binding is not None:self.token+=1
            self.producer.disarm()
    def drain(self):
        with self.lock:
            result=tuple(self.outputs);self.outputs.clear();return result
    def status(self):
        with self.lock:return dict(frames=self.frames,skipped=self.skipped,pending=len(self.outputs),
                                   max_pending=self.max_pending,error=self.error,slot_capacity=1,retired_analysis=self.retired_analysis,
                                   detectors=dict(self.producer.last))
    def run(self):
        try:
            import numpy as np
            while not self.stop_event.wait(.01):
                with self.lock:
                    if not self.slot or not self.producer.binding:continue
                    if self.reader.error:raise RuntimeError(self.reader.error)
                    if self.reader.done.is_set():raise RuntimeError('motion transport ended')
                    slot=self.slot;previous=self.previous;token=self.token;producer=self.producer
                    width,height=self.width,self.height
                    if not producer.due(self.clock()):continue
                    # Processing uses worker-owned detectors; arming replaces them.
                    binding=producer.binding;detectors=producer.detectors;triggers=producer.triggers
                generation,raw=slot.newest(previous)
                if raw is None:continue
                self.skipped+=max(0,generation-previous-1)
                image=np.frombuffer(raw,dtype=np.uint8).reshape(height,width)
                # Do not hold ingress lock during expensive image operations.
                local=MotionProducer(producer.resources)
                local.binding=binding;local.arm_id=producer.arm_id;local.detectors=detectors;local.triggers=triggers
                onset=local.observe(image,generation,self.clock())
                with self.lock:
                    if token!=self.token:
                        self.retired_analysis+=1;continue  # never emit retired-generation observations
                    self.previous=generation;self.frames+=1;producer.last=local.last
                    if len(self.outputs)+len(onset)>64:raise RuntimeError('motion occurrence ingress overflow')
                    self.outputs.extend(onset);self.max_pending=max(self.max_pending,len(self.outputs))
        except Exception as exc:
            with self.lock:self.error=str(exc)[:1024]
    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(3)
            if self.thread.is_alive():raise RuntimeError('motion worker cleanup timeout')
        self.disarm()
