import json
from contextlib import contextmanager
from fractions import Fraction
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import numpy as np
import test_camera_program_video_adapter as old
from camera_shared.motion import MotionProducer
from vrecorder.session import Session,arguments,capture_command
from vrecorder.motion import MotionWorker
from capture_common.program.runtime_model import State
from test_motion_detector import config,frame


def document(capture=False,manual=False):
    ts=[dict(id='m',source='motion',parameters={'detector_ref':'d','emit':'onset'})]
    a=old.phase('a',capture,fps=30,edges=[old.edge('b',trigger='m')])
    if manual:
        ts.append(dict(id='go',source='manual'));a['transitions'].append(dict(id='manual',to='b',priority=0,when={'trigger':'go'}))
    return old.document([a,old.phase('b',fps=120)],triggers=ts)


class BindingTests(unittest.TestCase):
    @contextmanager
    def temp(self):
        self._s=None
        with tempfile.TemporaryDirectory() as tmp:
            try:yield tmp
            finally:
                if self._s:self._s.close()

    def session(self,tmp,doc=None,*,real_clock=False,motion_config=None,preview=False,record_input='mjpeg'):
        args=arguments(['--output',str(Path(tmp)/'s'),'--synthetic','--width','160','--height','100',
            '--fps','30','--preview','off','--startup-warmup-seconds','.02','--analysis','off'])
        args.motion_resources={'d':motion_config or config(changed_fraction_threshold=1)}
        args.preview=preview;args.record_input=record_input
        s=Session(args)
        try:s.open()
        except BaseException:s.close();raise
        self.f=old.AdapterTests();self.f.clock=old.Clock()
        if not real_clock:s.camera_program.clock=self.f.clock
        s.camera_program.id_factory=lambda:'motion-video'
        self._s=s
        if doc:
            p=Path(tmp)/'p.json';p.write_text(json.dumps(doc));s.camera_program.load(p)
        return s
    def drain(self,s,state=State.ACTIVE):return self.f.drain(s,state)
    def start(self,s):s.camera_program.start();self.drain(s)
    def onset(self,s):
        snap=s.camera_program.coordinator.snapshot();p=MotionProducer(s.args.motion_resources)
        triggers=[t for t in s.camera_program.plan.triggers if t.source=='motion']
        p.arm((snap.execution_id,snap.phase_id,snap.phase_generation,s.owner_generation),triggers)
        for i,n in enumerate((0,255,0)):
            self.f.clock.set((i+1)*.2);out=p.observe(np.full((100,160),n,np.uint8),i,self.f.clock())
        return out[0]
    def test_wait_motion_starts_recording(self):
        with self.temp() as tmp:
            s=self.session(tmp,document());self.start(s);self.assertIsNone(s.gate.active)
            o=self.onset(s);self.assertTrue(s.camera_program.submit_motion(o).accepted)
            self.drain_after(s);self.assertEqual(s.camera_program.status()['phase_id'],'b')
            self.assertEqual(s.gate.state,'RECORDING');self.assertEqual(len(s.gate.records),0)
    def drain_after(self,s):s.camera_program.poll();return self.drain(s)
    def test_active_motion_low_to_high_safe_boundary(self):
        with self.temp() as tmp:
            s=self.session(tmp,document(True));self.start(s);s.wait(.15,'source')
            s.camera_program.submit_motion(self.onset(s));self.drain_after(s)
            self.assertEqual(len(s.gate.records),1);self.assertEqual(s.args.fps,120)
            self.assertEqual(s.gate.records[0]['camera_program']['phase_id'],'a')
            self.assertEqual(s.gate.active[1]['camera_program']['trigger']['source'],'motion')
            self.assertEqual(s.readiness.summary()['startup_warmup_seconds_requested'],.02)
    def test_stale_phase_rejected(self):
        with self.temp() as tmp:
            s=self.session(tmp,document());self.start(s);o=self.onset(s);s.camera_program.submit_motion(o);self.drain_after(s)
            self.assertFalse(s.camera_program.submit_motion(o).accepted)  # source generation retired too
    def test_paused_occurrence_rejected(self):
        with self.temp() as tmp:
            s=self.session(tmp,document());self.start(s);o=self.onset(s);s.camera_program.pause()
            self.assertFalse(s.camera_program.submit_motion(o).accepted);s.camera_program.resume();s.camera_program.poll()
            self.assertEqual(s.camera_program.status()['phase_id'],'a')
    def test_manual_or_motion_same_path_priority(self):
        with self.temp() as tmp:
            s=self.session(tmp,document(manual=True));self.start(s);o=self.onset(s)
            s.camera_program.trigger('go');s.camera_program.submit_motion(o);self.drain_after(s)
            self.assertEqual(s.gate.active[1]['camera_program']['transition_id'],'manual')
    def test_pause_resume_pending_onset_never_replayed(self):
        with self.temp() as tmp:
            s=self.session(tmp,document());self.start(s);o=self.onset(s)
            s.camera_program.pause();s.camera_program.resume()
            self.assertFalse(s.camera_program.submit_motion(o).accepted)
            s.camera_program.poll();self.assertEqual(s.camera_program.status()['phase_id'],'a')
    def test_worker_failure_fails_wait(self):
        with self.temp() as tmp:
            s=self.session(tmp,document());self.start(s);s.motion.error='injected detector failure';s.camera_program.poll()
            self.assertEqual(s.camera_program.status()['state'],'FAILED');self.assertIsNone(s.gate.active)
    def test_preview_off_actual_worker_receives_gray_frames(self):
        with self.temp() as tmp:
            s=self.session(tmp,document(),real_clock=True);self.start(s);pid=s.process.pid
            s.wait(.8,'motion-frames');self.assertGreaterEqual(s.motion.frames,2)
            self.assertIsNone(s.reader);self.assertIsNone(s.gui);self.assertEqual(s.process.pid,pid)
            self.assertLess(s.motion.frames,s.gate.count);self.assertIsNone(s.gate.active)
    def test_preview_view_no_motion_roi_or_boundary(self):
        with self.temp() as tmp:
            s=self.session(tmp,document(True));self.start(s);gate=s.gate.active;configuration=s.motion.producer.resources['d'].sha256
            s.set_preview_mode('fov');s.camera_program.poll();self.assertIs(s.gate.active,gate)
            self.assertEqual(s.motion.producer.resources['d'].sha256,configuration)
    def test_actual_synthetic_transport_onset_enters_capture(self):
        with self.temp() as tmp:
            s=self.session(tmp,document(),real_clock=True,motion_config=config());self.start(s)
            deadline=time.monotonic()+5
            while s.camera_program.status()['phase_id']=='a' and time.monotonic()<deadline:s.wait(.05,'qualified-transport')
            self.drain(s)
            self.assertEqual(s.camera_program.status()['phase_id'],'b');self.assertEqual(s.gate.state,'RECORDING')
            trigger=s.gate.active[1]['camera_program']['trigger']
            self.assertEqual(trigger['source'],'motion');self.assertEqual(trigger['source_detail']['qualification_count'],2)
            self.assertEqual(trigger['source_detail']['state_after'],'MOTION')
    def test_preview_and_motion_two_bounded_outputs_one_owner(self):
        with self.temp() as tmp:
            s=self.session(tmp,document(),real_clock=True,preview=True);self.start(s);s.wait(.5,'two-branches')
            self.assertGreater(s.reader.frames,0);self.assertGreater(s.motion.frames,0)
            self.assertEqual(s.summary['capture_command'].count('-i'),1)
    def test_ffv1_compatibility_motion_branch(self):
        with self.temp() as tmp:
            s=self.session(tmp,document(),real_clock=True,record_input='ffv1');self.start(s);s.wait(.5,'ffv1-branch')
            self.assertGreater(s.motion.frames,0);self.assertIsNone(s.gate.active)
    def test_canonical_preview_patch_does_not_rearm_detector(self):
        with self.temp() as tmp:
            d=document();d['phases'][0]['events']=[old.evt(after=.25,preview_view='fov')]
            s=self.session(tmp,d);self.start(s);arm=s.motion.producer.arm_id
            self.f.clock.set(.3);s.camera_program.poll()
            self.assertEqual(s.motion.producer.arm_id,arm)
            self.drain(s);self.assertEqual(s.motion.producer.arm_id,arm)
            self.assertEqual(s.camera_program.status()['phase_id'],'a')
    def test_known_required_detector_failure_fences_gate(self):
        with self.temp() as tmp:
            s=self.session(tmp,document(True));s.motion.error='detector dead'
            s.camera_program.coordinator.start()
            request=s.camera_program.coordinator.snapshot().active_operation
            s.camera_program.request=request
            with self.assertRaisesRegex(RuntimeError,'detector unavailable'):s.camera_program.open_gate('never',request)
            self.assertIsNone(s.gate.active)
    def test_source_owner_generation_rejected(self):
        with self.temp() as tmp:
            s=self.session(tmp,document());self.start(s);o=self.onset(s);s.owner_generation+=1
            self.assertFalse(s.camera_program.submit_motion(o).accepted);self.assertIsNone(s.gate.active)
    def test_transport_count_pts_recording_unchanged(self):
        with self.temp() as tmp:
            s=self.session(tmp,old.document([old.phase('a',fps=30)]),real_clock=True);pid=s.process.pid
            self.start(s);s.wait(.5,'clip');s.camera_program.stop();self.drain(s,State.STOPPED)
            r=s.gate.records[0];self.assertEqual(r['session_status'],'completed')
            pts=(s.directory/(r['name']+'.pts')).read_text().splitlines()[1:]
            self.assertEqual(len(pts),r['accepted_packets']);self.assertEqual(s.process.pid,pid)
            self.assertEqual(s.summary['record_input'],'mjpeg');self.assertEqual(s.motion.max_pending,0)
    def test_missing_resources_reject_without_gate(self):
        from vrecorder.program_adapter import VideoProfile
        from capture_common.program import compile_program,parse_program
        with self.assertRaises(ValueError):compile_program(parse_program(json.dumps(document())),{'video.v1':VideoProfile()})
    def test_motion_cleanup_error_still_closes_source(self):
        with self.temp() as tmp:
            s=self.session(tmp,document());self.start(s);original=s.motion.close
            def fail_close():original();raise RuntimeError('injected analysis cleanup failure')
            with patch.object(s.motion,'close',side_effect=fail_close):
                with self.assertRaisesRegex(RuntimeError,'analysis cleanup failure'):s.close()
            self.assertIsNotNone(s.process.poll());self.assertTrue(s.events.closed)
            self.assertIn('motion_cleanup_error',json.loads((s.directory/'session.json').read_text()))
    def test_motion_command_path_single_input(self):
        with self.temp() as tmp:
            s=self.session(tmp);argv=s.summary['capture_command']
            self.assertEqual(argv.count('-i'),1);self.assertIn('format=gray',argv[argv.index('-filter_complex')+1])
            self.assertIn("select=",argv[argv.index('-filter_complex')+1])
            self.assertIn('drop_pkts_on_overflow=1',' '.join(argv))


class BoundsTests(unittest.TestCase):
    def test_occurrence_ingress_capacity_explicit_failure(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from test_motion_detector import trigger
        ticks=iter((0,200000000,400000000,600000000))
        w=MotionWorker({'d':config(consecutive_frames=1)},clock=lambda:next(ticks))
        slot=SimpleNamespace(generation=SimpleNamespace(value=0),newest=Mock(side_effect=[
            (1,bytes(192)),(2,bytes([255])*192)]))
        reader=SimpleNamespace(error=None,done=threading.Event())
        w.slot=slot;w.reader=reader;w.width=16;w.height=12
        w.arm(('e','p',1,1),[trigger()]);w.outputs.extend([object()]*64)
        w.stop_event=SimpleNamespace(wait=Mock(side_effect=[False,False,True]))
        w.run()
        self.assertIn('overflow',w.error);self.assertEqual(len(w.outputs),64)
        self.assertEqual(len(w.drain()),64)
    def test_processing_does_not_block_ingress_and_retired_output(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from test_motion_detector import trigger
        from camera_shared.motion import MotionDetector
        w=MotionWorker({'d':config()},clock=lambda:0)
        w.slot=SimpleNamespace(generation=SimpleNamespace(value=0),newest=Mock(return_value=(1,bytes(192))))
        w.reader=SimpleNamespace(error=None,done=threading.Event());w.width=16;w.height=12
        w.arm(('e','p',1,1),[trigger()]);entered=threading.Event();release=threading.Event()
        original=MotionDetector.observe
        def blocked(detector,*a):entered.set();release.wait(2);return original(detector,*a)
        with patch.object(MotionDetector,'observe',new=blocked):
            w.thread=threading.Thread(target=w.run,daemon=True);w.thread.start()
            try:
                self.assertTrue(entered.wait(1));w.disarm();release.set()
            finally:release.set();w.close()
        self.assertEqual(len(w.outputs),0);self.assertIsNone(w.error);self.assertEqual(w.retired_analysis,1)
    def test_source_rate_not_analyzer_rate(self):
        from test_motion_detector import trigger
        p=MotionProducer({'d':config()});p.arm(('e','p',1,1),[trigger()])
        for i in range(200):p.observe(frame(i%2*255),i,i*5000000)
        self.assertGreaterEqual(p.detectors['d'].skipped,190);self.assertEqual(len(p.detectors),1)
    def test_no_processing_on_capture_packet_thread(self):
        import inspect
        self.assertNotIn('observe(',inspect.getsource(Session._packets));self.assertNotIn('motion',inspect.getsource(Session._packets))
