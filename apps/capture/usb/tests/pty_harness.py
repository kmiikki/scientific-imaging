"""Subprocess fixture for the POSIX terminal/capture integration test."""
import sys
import signal
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import threading
import time
import numpy as np
from capture_common.clock import SessionClock
from tlcam.config import resolve
from tlcam.runtime import capture_loop
from tlcam.storage import SessionStorage
from tlcam.terminal import Terminal

class Camera:
    def __init__(self):self.n=0
    def get(self,*,deadline):
        time.sleep(.005);self.n+=1
        return (1,self.n),time.perf_counter(),np.zeros((12,16,3),np.uint8)
    def readback(self,*,deadline):return dict(at=time.perf_counter(),values={},source='test')
    def close(self):pass

if __name__=='__main__':
    limit=int(sys.argv[2]) if len(sys.argv)>2 else None
    r=resolve(cwd=Path(sys.argv[1]),overrides={'capture':{'interval_s':.05,'duration_s':5,'max_frames':limit},
        'camera':{'settings':{'resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},
        'exposure':{'auto':False,'exposure_ms':1},'white_balance':{'auto':True}}},'output':{'format':'png'}})
    stop=threading.Event()
    signal.signal(signal.SIGINT,lambda *_:stop.set())
    store=SessionStorage(r,{},{});term=Terminal(True).start()
    print('HARNESS_READY',flush=True)
    try:
        m=capture_loop(r.settings,Camera(),store,SessionClock(),stop,terminal=term)
        print('HARNESS_STOP '+str(m.stopped),flush=True)
    finally:store.close();term.close()
