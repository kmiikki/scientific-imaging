import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import numpy as np
import test_camera_program_timelapse_adapter as old
import test_runtime as rt
from camera_shared.motion import MotionProducer
from capture_common.clock import SessionClock
from capture_common.program.runtime_model import State
from tlcam.program_adapter import TimelapseProgramAdapter
from tlcam.events import parse_command
from test_motion_detector import config,frame


def motion_plan(capture=False,manual=False):
    ts=[dict(id='m',source='motion',parameters={'detector_ref':'d','emit':'onset'})]
    a=old.phase('a',capture,None if not capture else 10,'b',{'trigger':'m'})
    if manual:
        ts.append(dict(id='go',source='manual'))
        a['transitions'].append(dict(id='manual',to='b',priority=1,when={'trigger':'go'}))
    return old.plan([a,old.phase('b',True,1,when={'after_s':1})],triggers=ts)


class BindingTests(unittest.TestCase):
    def setUp(self):
        self.f=old.AdapterTests();self.f.setUp();self.addCleanup(self.f.tearDown)
        self.a=self.f.a;self.a.motion=MotionProducer({'d':config()});self.m=self.f.m
    def start(self,capture=False,manual=False):self.f.start(motion_plan(capture,manual))
    def see(self,n):
        self.f.time.add('.2');self.a.observe_motion(frame(n),self.f.time.ns(),self.f.time.ns())
    def onset(self):
        for n in (0,255,0):self.see(n)
    def test_wait_to_capture(self):
        self.start();self.onset();self.assertIsNone(self.m.next_capture);self.a.poll()
        self.assertEqual(self.a.status()['phase_id'],'b');self.assertIsNotNone(self.m.next_capture)
        self.assertEqual(self.m.saved,0)
    def test_capture_to_capture_fresh_grid(self):
        self.start(True);old_grid=self.m.normal;self.onset();self.a.poll()
        self.assertIsNot(old_grid,self.m.normal);self.assertEqual(self.m.current,1)
    def test_protected_cycle(self):
        self.start(True);attempt=self.m.begin(0);self.onset();self.a.poll()
        self.assertIs(self.m.attempt,attempt);self.assertEqual(self.a.status()['phase_id'],'a')
        self.m.finish(self.f.clock.now());self.a.poll();self.assertEqual(self.a.status()['phase_id'],'b')
    def test_no_legacy_grid(self):
        self.start();self.onset();self.assertIsNone(self.m.motion);self.assertFalse(self.m.burst)
    def test_paused_no_observation(self):
        self.start();self.a.pause();self.onset();self.a.resume();self.a.poll()
        self.assertEqual(self.a.status()['phase_id'],'a')
    def test_stale_generation(self):
        self.start();self.see(0);self.see(255);self.f.time.add('.2')
        out=self.a.motion.observe(frame(0),99,self.f.time.ns())[0]
        self.a.submit_motion(out);self.a.poll()
        self.assertFalse(self.a.submit_motion(out).accepted);self.assertEqual(self.a.status()['phase_id'],'b')
    def test_stale_recovery_generation(self):
        self.start();self.see(0);self.see(255);self.f.time.add('.2')
        out=self.a.motion.observe(frame(0),99,self.f.time.ns())[0];self.a.reset_motion()
        self.assertFalse(self.a.submit_motion(out).accepted);self.assertEqual(self.a.motion_last_decision,'stale_motion_arm_or_source_generation')
    def test_paused_onset_not_replayed_at_same_clock_tick(self):
        self.start();self.see(0);self.see(255);self.f.time.add('.2')
        onset=self.a.motion.observe(frame(0),99,self.f.time.ns())[0]
        self.a.pause();self.a.resume()
        self.assertFalse(self.a.submit_motion(onset).accepted);self.a.poll()
        self.assertEqual(self.a.status()['phase_id'],'a')
    def test_detector_failure(self):
        self.start()
        with patch.object(self.a.motion,'observe',side_effect=RuntimeError('detector dead')):self.see(0)
        self.assertEqual(self.a.status()['state'],'FAILED');self.assertIsNone(self.m.next_capture)
    def test_manual_or_motion_earliest(self):
        self.start(manual=True);self.a.trigger('go');self.onset();self.a.poll()
        self.assertEqual(self.a.entry_request.transition_id,'manual')
    def test_motion_provenance(self):
        self.start();self.onset();self.a.poll();data=self.a.image_context()
        trigger=data['entry_request']['trigger'];self.assertEqual(trigger['source'],'motion')
        self.assertIn('config_sha256',trigger['source_detail']);self.assertEqual(trigger['phase_generation'],1)
    def test_resources_missing_reject(self):
        self.a.motion=MotionProducer({})
        with self.assertRaises(ValueError):self.f.load(motion_plan())
    def test_resource_command(self):
        event=parse_command('camera-program detectors "my resources.json"')
        self.assertEqual(event.data['path'],'my resources.json')
    def test_no_motion_outgoing_disarmed(self):
        self.start();self.onset();self.a.poll();self.assertFalse(self.a.motion_due())


class MainLoopTests(unittest.TestCase):
    def loop(self,capture=False):
        from tlcam.runtime import capture_loop
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);root=Path(tmp.name)
        p=root/'p.json';p.write_text(json.dumps(motion_plan(capture)))
        d=root/'d.json';d.write_text(json.dumps(dict(format='motion-detectors',version=1,detectors={'d':dict(analysis_width=16,blur_kernel=1)})))
        r=rt.resolve(cwd=root,overrides={'camera':{'selector':{'device':'test'},'settings':{
            'resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},
            'exposure':{'auto':True},'white_balance':{'auto':True}}},'capture':{'interval_s':10,'duration_s':3},
            'preview':{'enabled':False},'output':{'format':'png'}})
        vt=rt.VirtualTime();clock=SessionClock(counter=vt.now);camera=rt.FakeCamera(vt,frames=lambda n:frame(255 if n%2 else 0))
        store=rt.SessionStorage(r,{},dict(controls={},source='fake'));self.addCleanup(store.close)
        commands=[f'camera-program detectors {d}',f'camera-program load {p}','camera-program start']
        class Terminal:
            echo=False
            def drain(self):out=commands[:];commands.clear();return out
            def emit(self,*a,**k):pass
            def update(self,*a):pass
            def close(self):pass
            def page(self,*a):pass
        m=capture_loop(r.settings,camera,store,clock,vt,terminal=Terminal())
        rows=list(csv.DictReader(Path(store.images.full_path).open()))
        return m,store,rows,camera
    def test_wait_saves_only_after_onset_actual_mainloop(self):
        m,s,rows,c=self.loop();self.assertTrue(rows);self.assertGreaterEqual(float(rows[0]['time']),.4)
        self.assertEqual(m.dropped,0);self.assertTrue(c.closed);self.assertEqual(s.document['session']['camera_program']['state'],'COMPLETED')
        self.assertTrue(all(json.loads(r['camera_program'])['phase_id']=='b' for r in csv.DictReader(Path(s.logs['program-images'].full_path).open())))
    def test_capture_transition_actual_mainloop(self):
        m,s,rows,c=self.loop(True);self.assertTrue(rows)
        contexts=[json.loads(r['camera_program']) for r in csv.DictReader(Path(s.logs['program-images'].full_path).open())]
        self.assertEqual({x['phase_id'] for x in contexts},{'a','b'})
        self.assertEqual(s.document['session']['camera_program']['state'],'COMPLETED');self.assertIsNone(m.motion)
