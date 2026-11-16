"""Video binding tests: fake-clock coordinator + real camera-free Session path."""
import contextlib
from dataclasses import replace
from fractions import Fraction
import io
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from camera_shared.roi_common import create_roi
from capture_common.program import parse_program,compile_program,ProgramError
from capture_common.program.runtime_model import State,TriggerOccurrence
from vrecorder.program_adapter import VideoProfile,VideoProgramAdapter
from vrecorder.session import Session,arguments
from vrecorder.transitions import TransitionEngine


class Clock:
    def __init__(self):self.now=0
    def __call__(self):return self.now
    def set(self,value):self.now=int(Fraction(str(value))*1_000_000_000)


def phase(id,capture=True,fps=120,edges=(),events=(),**extra):
    return dict(id=id,capture=capture,settings=dict(fps=fps,recording_view='fov',preview_view='follow'),
                transitions=list(edges),events=list(events),**extra)

def edge(to=None,**when):return dict(id='exit',to=to,priority=1,when=when or dict(after_s=1))
def evt(after=1,**values):return dict(id='change',after_s=after,set=values)
def document(phases=None,triggers=()):return dict(format='camera-program',version=1,id='camera-test',
    capture_domain='video',profile='video.v1',entry_phase='a',phases=phases or [phase('a')],triggers=list(triggers))


class ProfileTests(unittest.TestCase):
    def compile(self,d):return compile_program(parse_program(json.dumps(d)),{'video.v1':VideoProfile()})
    def test_video_profile(self):self.assertEqual(self.compile(document()).profile,'video.v1')
    def test_motion_rejected(self):
        with self.assertRaises(ProgramError):self.compile(document(triggers=[dict(id='go',source='motion')]))
    def test_manual_parameters_rejected(self):
        with self.assertRaises(ProgramError):self.compile(document(triggers=[dict(id='go',source='manual',parameters={'x':1})]))
    def test_invalid_views(self):
        d=document();d['phases'][0]['settings']['preview_view']='invalid'
        with self.assertRaises(ProgramError):self.compile(d)
    def test_capture_required_fields(self):
        d=document();d['phases'][0]['settings']={}
        with self.assertRaises(ProgramError):self.compile(d)
    def test_noncapture_empty_allowed(self):
        d=document();d['phases'][0].update(capture=False,settings={})
        self.assertEqual(dict(self.compile(d).phases[0].entry_settings),{})
    def test_timelapse_not_video(self):
        d=document();d['capture_domain']='timelapse'
        with self.assertRaises(ProgramError):self.compile(d)


class AdapterTests(unittest.TestCase):
    def session(self,tmp,doc=None):
        a=arguments(['--output',str(Path(tmp)/'session'),'--synthetic','--width','160','--height','100',
             '--fps','120','--preview','off','--startup-warmup-seconds','.02','--analysis','off'])
        a.roi_config=create_roi(160,100,20,10,80,60,arbitrary_dimensions=True,adjustment='none')
        s=Session(a)
        try:s.open()
        except BaseException:s.close();raise
        self.clock=Clock();s.camera_program.clock=self.clock;s.camera_program.id_factory=lambda:'exec-video'
        if doc is not None:self.load(s,tmp,doc)
        return s
    def load(self,s,tmp,doc):
        p=Path(tmp)/'camera.json';p.write_text(json.dumps(doc));s.camera_program.load(p);return p
    def drain(self,s,state=None):
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            s.camera_program.poll()
            snap=s.camera_program.coordinator.snapshot()
            if (state is None and snap.active_operation is None and s.camera_program.future is None) or (state is not None and snap.state==state and s.camera_program.future is None):return snap
            time.sleep(.01)
        self.fail('adapter failed to drain '+str(s.camera_program.status()))
    def start(self,s):s.camera_program.start();return self.drain(s,State.ACTIVE)
    def hold(self,s):s.wait(.1,'test-record')
    def jump(self,s,t,state=State.ACTIVE):self.clock.set(t);s.camera_program.poll();return self.drain(s,state)
    def check_clip(self,s,r,width=160,fps=120):
        self.assertEqual(r['session_status'],'completed');self.assertEqual(r['source_fps_requested'],fps)
        self.assertEqual(r['spatial']['recorded_width'],width)
        lines=(s.directory/(r['name']+'.pts')).read_text().splitlines()
        self.assertEqual(float(lines[1]),0);self.assertEqual(len(lines)-1,r['accepted_packets'])
        self.assertIsNone(r['integrity']['missing_frames'])
        committed=json.loads((s.directory/(r['name']+'.json')).read_text())
        self.assertEqual(committed['camera_program']['execution_id'],'exec-video')

    def test_load_preflight_no_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:self.load(s,tmp,document());self.assertIsNone(s.gate.active);self.assertEqual(s.args.fps,120)
            finally:s.close()
    def test_initial_capture_receipt_after_child_started(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document())
            try:
                snap=self.start(s);self.assertEqual(s.gate.state,'RECORDING');self.assertEqual(snap.phase_generation,1)
                self.hold(s);s.camera_program.stop();self.drain(s,State.STOPPED);self.check_clip(s,s.gate.records[0])
            finally:s.close()
    def test_initial_no_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',False)]))
            try:self.start(s);self.assertIsNone(s.gate.active);self.assertEqual(s.gate.records,[])
            finally:s.close()
    def test_true_to_true_same_mode_fresh_clip_same_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',edges=[edge('b')]),phase('b')]))
            try:
                pid=s.process.pid;gen=s.readiness.generation;self.start(s);self.hold(s);self.jump(s,1)
                self.assertEqual(len(s.gate.records),1);self.assertEqual(s.process.pid,pid);self.assertEqual(s.readiness.generation,gen)
                self.hold(s);s.camera_program.stop();self.drain(s,State.STOPPED)
                for r in s.gate.records:self.check_clip(s,r)
                self.assertEqual([r['camera_program']['phase_id'] for r in s.gate.records],['a','b'])
            finally:s.close()
    def test_true_false_true(self):
        d=document([phase('a',edges=[edge('b')]),phase('b',False,edges=[edge('c')]),phase('c')])
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,d)
            try:
                self.start(s);self.hold(s);self.jump(s,1);self.assertIsNone(s.gate.active)
                self.jump(s,2);self.assertEqual(len(s.gate.records),1);self.hold(s)
                s.camera_program.stop();self.drain(s,State.STOPPED);self.assertEqual(len(s.gate.records),2)
            finally:s.close()
    def test_false_to_false_no_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',False,edges=[edge('b')]),phase('b',False)]))
            try:self.start(s);self.jump(s,1);self.assertEqual(s.gate.records,[]);self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_fps_event_clip_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',events=[evt(fps=60)])]))
            try:
                self.start(s);self.hold(s);gen=s.readiness.generation;self.jump(s,1)
                self.assertEqual(len(s.gate.records),1);self.assertEqual(s.args.fps,60);self.assertEqual(s.readiness.generation,gen)
                self.hold(s);s.camera_program.stop();self.drain(s,State.STOPPED)
                self.check_clip(s,s.gate.records[1],fps=60)
                self.assertEqual([r['camera_program']['phase_generation'] for r in s.gate.records],[1,1])
                self.assertEqual(s.gate.records[1]['camera_program']['event_origins'][0]['id'],'change')
            finally:s.close()
    def test_spatial_event_clip_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',events=[evt(recording_view='roi')])]))
            try:
                pid=s.process.pid;self.start(s);self.hold(s);self.jump(s,1)
                self.assertEqual(len(s.gate.records),1);self.assertEqual(s.process.pid,pid)
                self.hold(s);s.camera_program.stop();self.drain(s,State.STOPPED);self.check_clip(s,s.gate.records[1],80)
            finally:s.close()
    def test_combined_fps_roi_one_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',events=[evt(fps=60,recording_view='roi')])]))
            try:
                self.start(s);self.hold(s);self.jump(s,1);self.assertEqual(len(s.gate.records),1)
                self.hold(s);s.camera_program.stop();self.drain(s,State.STOPPED);self.check_clip(s,s.gate.records[1],80,60)
            finally:s.close()
    def test_preview_only_no_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',events=[evt(preview_view='fov')])]))
            try:
                self.start(s);active=s.gate.active;pid=s.process.pid;gen=s.readiness.generation
                self.jump(s,1);self.assertIs(s.gate.active,active);self.assertEqual(s.gate.records,[])
                self.assertEqual(s.process.pid,pid);self.assertEqual(s.readiness.generation,gen)
            finally:s.close()
    def test_same_value_event_no_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',events=[evt(fps=120)])]))
            try:self.start(s);active=s.gate.active;self.jump(s,1);self.assertIs(s.gate.active,active);self.assertEqual(s.gate.records,[])
            finally:s.close()
    def test_stop_while_target_apply_fences_gate(self):
        d=document([phase('a',False,edges=[edge('b')]),phase('b',fps=60)])
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,d);entered=threading.Event();release=threading.Event();original=s.change_fps
            try:
                self.start(s)
                def slow(fps):entered.set();self.assertTrue(release.wait(5));original(fps)
                with patch.object(s,'change_fps',side_effect=slow):
                    self.clock.set(1);s.camera_program.poll();self.assertTrue(entered.wait(5))
                    s.camera_program.stop();release.set();self.drain(s,State.STOPPED)
                self.assertIsNone(s.gate.active);self.assertEqual(s.gate.records,[])
                self.assertEqual(s.camera_program.coordinator.snapshot().phase_generation,1)
            finally:release.set();s.close()
    def test_stop_active_receipt(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document())
            try:self.start(s);self.hold(s);s.camera_program.stop();self.drain(s,State.STOPPED);self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_pause_capture_continues_no_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',events=[evt(preview_view='fov')])]))
            try:
                self.start(s);active=s.gate.active;self.clock.set(.5);s.camera_program.pause();self.clock.set(10);s.wait(.1,'paused')
                self.assertIs(s.gate.active,active);self.assertEqual(s.spatial.preview_mode,'follow')
                self.assertEqual(s.camera_program.coordinator.snapshot().program_elapsed_s,Fraction(1,2))
                s.camera_program.resume();self.clock.set(10.5);s.camera_program.poll();self.drain(s)
                self.assertEqual(s.spatial.preview_mode,'fov');self.assertIs(s.gate.active,active)
            finally:s.close()
    def test_manual_trigger_ingress(self):
        d=document([phase('a',False,edges=[edge('b',trigger='go')]),phase('b')],triggers=[dict(id='go',source='manual')])
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,d)
            try:
                self.start(s);self.assertFalse(s.camera_program.trigger('unknown').accepted)
                self.assertTrue(s.camera_program.trigger('go').accepted);s.camera_program.poll();self.drain(s,State.ACTIVE)
                self.assertEqual(s.camera_program.coordinator.snapshot().phase_id,'b');self.assertEqual(s.gate.state,'RECORDING')
                self.assertEqual(s.gate.active[1]['camera_program']['trigger']['trigger_id'],'go')
            finally:s.close()
    def test_absolute_expired_skip(self):
        d=document([phase('a',False,edges=[edge('b')]),phase('b',edges=[edge(None,at_program_s=2)])])
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,d)
            try:self.start(s);self.jump(s,3,State.COMPLETED);self.assertEqual(s.gate.records,[]);self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_explicit_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',edges=[edge()])]))
            try:self.start(s);self.hold(s);self.jump(s,1,State.COMPLETED);self.assertEqual(len(s.gate.records),1)
            finally:s.close()
    def test_failed_finalization_blocks_next_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',edges=[edge('b')]),phase('b')]))
            try:
                self.start(s);self.hold(s);original=s.gate.stop
                def bad():r=original();r['session_status']='failed';r['error']='injected failure';return r
                with patch.object(s.gate,'stop',side_effect=bad):self.jump(s,1,State.FAILED)
                self.assertIsNone(s.gate.active);self.assertEqual(len(s.gate.records),1)
                self.assertEqual(s.camera_program.coordinator.snapshot().phase_id,'a')
            finally:s.close()
    def test_accepted_warning_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',edges=[edge('b')]),phase('b')]))
            try:
                self.start(s);self.hold(s);original=s.gate.stop
                def warn():r=original();r['session_status']='completed_with_integrity_warnings';return r
                with patch.object(s.gate,'stop',side_effect=warn):self.jump(s,1)
                self.assertEqual(s.camera_program.coordinator.snapshot().phase_id,'b');self.assertEqual(s.gate.state,'RECORDING')
            finally:s.close()
    def test_unsupported_fps_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                with self.assertRaisesRegex(ValueError,'unsupported FPS'):self.load(s,tmp,document([phase('a',fps=123)]))
                self.assertIsNone(s.gate.active);self.assertEqual(s.args.fps,120)
            finally:s.close()
    def test_manual_exposure_all_phases_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp);s.args.settings={'exposure':{'auto':False,'exposure_ms':10}}
            try:
                with self.assertRaisesRegex(ValueError,'exposure_ms'):self.load(s,tmp,document())
                self.assertEqual(s.gate.records,[])
            finally:s.close()
    def test_roi_prerequisite_preflight(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp);s.spatial.roi=None;s.spatial.rectangle=None
            try:
                d=document();d['phases'][0]['settings']['recording_view']='roi'
                with self.assertRaises(ValueError):self.load(s,tmp,d)
                self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_no_manual_start_in_wait_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',False)]))
            try:
                self.start(s)
                with self.assertRaises(RuntimeError):s.start_recording('illegal')
                self.assertEqual(s.gate.records,[])
            finally:s.close()
    def test_application_stop_terminates_program(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document())
            try:self.start(s);self.hold(s);s.stop_recording();self.assertEqual(s.camera_program.status()['state'],'STOPPED')
            finally:s.close()
    def test_close_stops_program_before_owner(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document())
            try:
                self.start(s);self.hold(s)
                shutdown_owner=s._shutdown_owner
                def ordered_shutdown():
                    self.assertEqual(s.camera_program.status()['state'],'STOPPED')
                    self.assertIsNone(s.camera_program.future);self.assertIsNone(s.gate.active)
                    self.assertIsNone(s.process.poll())
                    return shutdown_owner()
                # An explicit normal stop finalizes the program before owner shutdown.
                with patch.object(s,'_shutdown_owner',side_effect=ordered_shutdown) as shutdown:
                    s.close(normal_stop=True)
                shutdown.assert_called_once()
                self.assertEqual(s.camera_program.status()['state'],'STOPPED');self.assertIsNotNone(s.process.poll())
                self.assertIsNone(s.camera_program.future);self.assertEqual(s.gate.state,'CLOSED')
                self.assertEqual(s.gate.records[0]['session_status'],'completed')
                self.assertTrue(s.gate.records[0]['integrity']['publication_performed'])
                self.assertEqual(s.summary['owner_returncode'],0);self.assertEqual(s.summary['demux_returncode'],0)
                self.assertEqual(s.summary['cleanup_errors'],[])
                self.assertTrue(s.summary['packet_reader_stopped']);self.assertFalse(s.engine.thread.is_alive())
            finally:s.close()

    def test_close_without_normal_stop_preserves_program_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document())
            try:
                self.start(s);self.hold(s);s.close()
                status=s.camera_program.status()
                self.assertEqual(status['state'],'FAILED')
                self.assertEqual(status['failure_reason'],'session closed without a normal recording stop')
                self.assertIsNotNone(s.process.poll());self.assertIsNone(s.camera_program.future)
                self.assertEqual(s.gate.state,'CLOSED');self.assertIsNone(s.gate.active)
                self.assertEqual(s.gate.records[0]['session_status'],'failed')
                self.assertFalse(s.gate.records[0]['integrity']['publication_performed'])
                self.assertFalse((s.directory/(s.gate.records[0]['name']+'.mkv')).exists())
                self.assertFalse((s.directory/(s.gate.records[0]['name']+'.pts')).exists())
                self.assertEqual(s.summary['owner_returncode'],0);self.assertEqual(s.summary['demux_returncode'],0)
                self.assertEqual(s.summary['cleanup_errors'],[])
                self.assertTrue(s.summary['packet_reader_stopped']);self.assertFalse(s.engine.thread.is_alive())
            finally:s.close()
    def test_explicit_cli_namespace_and_trigger(self):
        from vrecorder.session_cli import run_ui
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp);p=self.load(s,tmp,document([phase('a',False)]));out=io.StringIO()
            commands=f'camera-program load {p}\ncamera-program start\ncamera-program status\ntrigger unknown\ncamera-program stop\nclose\n'
            try:
                with patch('vrecorder.session_cli.select.select',return_value=([True],[],[])),patch('vrecorder.session_cli.sys.stdin',io.StringIO(commands)),contextlib.redirect_stdout(out):run_ui(s,SimpleNamespace(auto_record=False),None)
                s.camera_program.close();self.assertNotIn('Command error',out.getvalue());self.assertEqual(s.program.state,'unloaded')
            finally:s.close()

    def test_readiness_failure_blocks_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document())
            try:
                with patch.object(s,'wait_ready',side_effect=TimeoutError('injected readiness failure')):
                    s.camera_program.start();self.drain(s,State.FAILED)
                self.assertEqual(s.gate.records,[]);self.assertIsNone(s.gate.active)
                self.assertIn('readiness',s.camera_program.status()['failure_reason'])
            finally:s.close()
    def test_apply_failure_blocks_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',fps=60)]))
            try:
                with patch.object(s,'apply_transition',side_effect=RuntimeError('injected apply failure')):
                    s.camera_program.start();self.drain(s,State.FAILED)
                self.assertEqual(s.gate.records,[]);self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_source_failure_fences_next_phase(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',edges=[edge('b')]),phase('b')]))
            try:
                self.start(s);self.hold(s);s.gate.source_failed('injected broker interruption')
                self.clock.set(2);s.camera_program.poll();self.drain(s,State.FAILED)
                self.assertEqual(len(s.gate.records),1);self.assertEqual(s.gate.records[0]['session_status'],'failed')
                self.assertEqual(s.camera_program.status()['phase_id'],'a');self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_stop_cleanup_failure_is_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document())
            try:
                self.start(s);self.hold(s);original=s.gate.stop
                def bad():
                    result=original();raise OSError('injected cleanup failure')
                with patch.object(s.gate,'stop',side_effect=bad):
                    s.camera_program.stop();self.drain(s,State.FAILED)
                self.assertIn('cleanup failure',s.camera_program.status()['failure_reason'])
                self.assertIsNone(s.gate.active);self.assertTrue(s.camera_program.cleanup_done)
            finally:s.close()
    def test_stale_manual_occurrence_rejected(self):
        d=document([phase('a',False,edges=[edge('b',trigger='go')]),phase('b',False,edges=[edge(None,trigger='go')])],triggers=[dict(id='go',source='manual')])
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,d)
            try:
                snap=self.start(s);old=TriggerOccurrence('delayed',snap.execution_id,snap.phase_generation,'go','manual',self.clock(),snap.phase_id)
                self.assertTrue(s.camera_program.trigger('go').accepted);s.camera_program.poll();self.drain(s,State.ACTIVE)
                self.assertFalse(s.camera_program.coordinator.submit_trigger(old).accepted)
                self.assertEqual(s.camera_program.status()['phase_id'],'b');self.assertEqual(s.gate.records,[])
            finally:s.close()
    def test_ramp_origins_and_same_phase_across_clips(self):
        d=document([phase('a',ramps=[dict(id='ramp',type='values',parameter='fps',start_s=1,hold_s=1,values=[60,120])])])
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,d)
            try:
                self.start(s);self.hold(s);self.jump(s,1);self.hold(s)
                self.jump(s,2);self.hold(s);s.camera_program.stop();self.drain(s,State.STOPPED)
                self.assertEqual(len(s.gate.records),3)
                for r in s.gate.records:self.assertEqual((r['camera_program']['phase_id'],r['camera_program']['phase_generation']),('a',1))
                for r in s.gate.records[1:]:
                    self.assertTrue(r['camera_program']['event_ids'])
                    self.assertIn('ramp',json.dumps(r['camera_program']['event_origins']))
            finally:s.close()
    def test_event_apply_failure_fails_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',events=[evt(preview_view='fov')])]))
            try:
                self.start(s)
                with patch.object(s,'apply_transition',side_effect=RuntimeError('injected setting failure')):
                    self.jump(s,1,State.FAILED)
                self.assertEqual(s.camera_program.status()['phase_id'],'a');self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_paused_trigger_rejected_no_replay(self):
        d=document([phase('a',False,edges=[edge('b',trigger='go')]),phase('b',False)],triggers=[dict(id='go',source='manual')])
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,d)
            try:
                self.start(s);s.camera_program.pause();self.assertFalse(s.camera_program.trigger('go').accepted)
                s.camera_program.resume();s.camera_program.poll();self.assertEqual(s.camera_program.status()['phase_id'],'a')
            finally:s.close()
    def test_log_failure_does_not_stall_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',False)]))
            try:
                self.start(s)
                with patch.object(s,'event',side_effect=OSError('injected event log error')):
                    s.camera_program.stop();self.drain(s,State.STOPPED)
                self.assertTrue(s.summary['camera_program_log_errors']);self.assertIsNone(s.camera_program.future)
            finally:s.close()
    def test_stop_already_stopping_then_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',False)]))
            self.start(s);s.camera_program.stop();s.camera_program.stop();s.close()
            self.assertEqual(s.camera_program.status()['state'],'STOPPED')
    def test_failed_execution_rejects_later_manual_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',False)]))
            try:
                self.start(s);s.camera_program.fail('injected failure');self.drain(s,State.FAILED)
                with self.assertRaises(RuntimeError):s.engine.request({'fps':60})
                self.assertEqual(s.args.fps,120);self.assertEqual(s.gate.records,[])
            finally:s.close()
    def test_barrier_busy_and_stop_fence_on_setting_reopen(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',events=[evt(fps=60)])]));entered=threading.Event();release=threading.Event();original=s.change_fps
            try:
                self.start(s);self.hold(s)
                def blocked(fps):entered.set();release.wait(5);original(fps)
                with patch.object(s,'change_fps',side_effect=blocked):
                    self.clock.set(1);s.camera_program.poll();self.assertTrue(entered.wait(3))
                    with self.assertRaisesRegex(RuntimeError,'busy'):s.engine.request({'preview':'fov'},wait=False)
                    s.camera_program.stop();release.set();self.drain(s,State.STOPPED)
                self.assertEqual(len(s.gate.records),1);self.assertIsNone(s.gate.active)
            finally:release.set();s.close()

    def test_legacy_running_program_preflight_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.program.state='paused'
                with self.assertRaisesRegex(RuntimeError,'legacy Program'):self.load(s,tmp,document())
                self.assertIsNone(s.gate.active)
                s.program.state='unloaded'
            finally:s.close()
    def test_absolute_timer_entry_without_skip(self):
        d=document([phase('a',False,edges=[edge('b',at_program_s=2)]),phase('b')])
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,d)
            try:
                self.start(s);self.jump(s,1);self.assertIsNone(s.gate.active)
                self.jump(s,2);self.assertEqual(s.camera_program.status()['phase_id'],'b')
                self.assertEqual(s.gate.state,'RECORDING')
                self.assertEqual(s.gate.active[1]['camera_program']['eligible_program_s'],{'numerator':2,'denominator':1})
            finally:s.close()
    def test_receipt_metadata_and_exit_provenance(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',events=[evt(preview_view='fov')])]))
            try:
                self.start(s);self.jump(s,1);self.hold(s)
                s.camera_program.stop();self.drain(s,State.STOPPED)
                doc=s.gate.records[0]['camera_program']
                self.assertTrue(doc['latest_apply_receipt']['success'])
                self.assertEqual(doc['latest_setting_request']['event_origins'][0]['id'],'change')
                self.assertEqual(doc['exit_request']['intent'],'stop')
                self.assertIn('source_sha256',doc);self.assertIn('normalized_sha256',doc)
                self.assertIn('entry_receipt_ack_monotonic_ns',doc)
            finally:s.close()

    def test_apply_timeout_fences_target_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',fps=60)]));entered=threading.Event();release=threading.Event();original=s.change_fps
            try:
                def blocked(fps):entered.set();release.wait(5);original(fps)
                with patch.object(s,'change_fps',side_effect=blocked):
                    s.camera_program.start();self.assertTrue(entered.wait(3))
                    self.clock.set(s.camera_program.timeout_ns/1e9+1);s.camera_program.poll()
                    self.assertEqual(s.camera_program.status()['state'],'FAILED')
                    release.set();self.drain(s,State.FAILED)
                self.assertIsNone(s.gate.active);self.assertEqual(s.gate.records,[])
                self.assertIn('timeout',s.camera_program.status()['failure_reason'])
            finally:release.set();s.close()
    def test_stop_before_effect_submission_does_not_apply_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp,document([phase('a',fps=60)]));entered=threading.Event();release=threading.Event();original=s.camera_program._effect
            try:
                generation=s.owner_generation
                def blocked(request,info):entered.set();release.wait(5);return original(request,info)
                with patch.object(s.camera_program,'_effect',side_effect=blocked):
                    s.camera_program.start();self.assertTrue(entered.wait(3))
                    s.camera_program.stop();release.set();self.drain(s,State.STOPPED)
                self.assertEqual(s.owner_generation,generation);self.assertEqual(s.args.fps,120)
                self.assertIsNone(s.gate.active);self.assertEqual(s.gate.records,[])
            finally:release.set();s.close()


if __name__=='__main__':unittest.main()
