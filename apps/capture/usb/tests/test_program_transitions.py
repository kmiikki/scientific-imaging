"""Shared desired-state validation, fake-clock programs, bounded transitions and real clips."""
import json
from pathlib import Path
import tempfile
import subprocess
import threading
import time
import unittest
from unittest.mock import patch
from camera_shared.roi_common import create_roi
from vrecorder.program import Program,expand_program
from vrecorder.transitions import TransitionEngine
from vrecorder.session import Session,arguments


class Clock:
    def __init__(self):self.now=0.
    def __call__(self):return self.now
    def advance(self,s):self.now+=s


def validate(values):
    if not values or set(values)-{'fps','recording','preview'}:raise ValueError('invalid fields')
    if 'fps' in values and (isinstance(values['fps'],bool) or values['fps'] not in (30,60,90,120,200)):raise ValueError('unsupported FPS')
    if 'recording' in values and values['recording'] not in ('fov','roi'):raise ValueError('bad recording view')
    if 'preview' in values and values['preview'] not in ('follow','fov','roi'):raise ValueError('bad preview view')
    return dict(values)


class ProgramTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.clock=Clock();self.state=dict(fps=120,recording='fov',preview='follow');self.log=[];self.applied=[]
        def apply(values,info):self.state.update(values);self.applied.append(info)
        self.engine=TransitionEngine(validate,apply,lambda:dict(self.state),lambda k,**d:self.log.append((k,d)),clock=self.clock)
        self.program=Program(self.engine,lambda k,**d:self.log.append((k,d)),clock=self.clock)
    def tearDown(self):self.engine.close(2);self.tmp.cleanup()
    def load(self,events=None,**extra):
        p=Path(self.tmp.name)/'program.json';p.write_text(json.dumps(dict(version=1,events=events or [{'at_s':1,'fps':60}],**extra)));self.program.load(p);return p
    def drain(self):
        deadline=time.monotonic()+2
        with self.engine.cv:
            while self.engine.active or self.engine.pending:
                remaining=deadline-time.monotonic()
                if remaining<=0:self.fail('transition worker hung')
                self.engine.cv.wait(remaining)
        self.program.poll()
    def test_schema_and_hash_canonical_event_order(self):
        p=self.load([{'at_s':2,'fps':30},{'at_s':0,'fps':60}]);self.assertEqual([e['at_s'] for e in self.program.timeline],[0,2]);self.assertEqual(len(self.program.identity['sha256']),64);self.assertEqual(self.program.identity['path'],str(p.resolve()));self.assertEqual(self.applied,[])
    def test_equal_time_nonconflicting_fields_one_transaction(self):
        self.load([{'at_s':0,'fps':60},{'at_s':0,'recording':'roi'},{'at_s':0,'preview':'fov'}]);self.program.start();self.drain();self.assertEqual(len(self.applied),1);self.assertEqual(self.state,dict(fps=60,recording='roi',preview='fov'))
    def test_conflicting_same_time_rejected_before_mutation(self):
        with self.assertRaises(ValueError):self.load([{'at_s':1,'fps':30},{'at_s':1,'fps':60}])
        self.assertEqual(self.state['fps'],120);self.assertEqual(self.program.state,'unloaded')
    def test_unknown_fields_and_invalid_version(self):
        for doc in ({'version':2,'events':[]},{'version':True,'events':[]},{'version':1,'unknown':1},{'version':1,'events':[{'at_s':0,'other':3}]}):
            with self.subTest(doc=doc),self.assertRaises(ValueError):expand_program(doc,validate)
    def test_nonfinite_negative_boolean_time_rejected(self):
        for v in (float('nan'),float('inf'),-1,True):
            with self.subTest(v=v),self.assertRaises(ValueError):self.load([{'at_s':v,'fps':60}])
    def test_unsupported_fps_all_events_prevalidated(self):
        with self.assertRaises(ValueError):self.load([{'at_s':0,'fps':60},{'at_s':9,'fps':123}])
        self.assertEqual(self.applied,[])
    def test_duplicate_json_keys_fail(self):
        p=Path(self.tmp.name)/'bad.json';p.write_text('{"version":1,"version":1,"events":[]}')
        with self.assertRaises(ValueError):self.program.load(p)
    def test_expanded_time_overflow_rejected(self):
        with self.assertRaisesRegex(ValueError,'finite'):expand_program({'version':1,'ramps':[dict(type='values',parameter='fps',start_s=1e308,hold_s=1e308,values=[60,30])]},validate)
    def test_empty_program_fails(self):
        with self.assertRaises(ValueError):expand_program({'version':1},validate)
    def test_values_ramp_expands_before_execution(self):
        self.load(ramps=[dict(type='values',parameter='fps',start_s=2,hold_s=3,values=[120,60,30])]);self.assertEqual([e['at_s'] for e in self.program.timeline],[1,2,5,8]);self.assertEqual([e['fps'] for e in self.program.timeline],[60,120,60,30]);self.assertEqual(self.applied,[])
    def test_linear_ramp_exact_supported_values(self):
        events=expand_program({'version':1,'ramps':[dict(type='linear',parameter='fps',start_s=0,**{'from':120,'to':30},duration_s=3,step_s=1)]},validate)
        self.assertEqual([e['fps'] for e in events],[120,90,60,30]);self.assertEqual([e['at_s'] for e in events],[0,1,2,3])
    def test_unsupported_linear_generated_fps_fails(self):
        with self.assertRaisesRegex(ValueError,'unsupported'):self.load(ramps=[dict(type='linear',parameter='fps',start_s=0,**{'from':120,'to':30},duration_s=2,step_s=1)])
    def test_ramp_unknown_parameter_and_event_bound(self):
        for ramp in (dict(type='values',parameter='exposure',start_s=0,hold_s=1,values=[30]),dict(type='linear',parameter='fps',start_s=0,**{'from':120,'to':30},duration_s=5000,step_s=1)):
            with self.subTest(ramp=ramp),self.assertRaises(ValueError):self.load(ramps=[ramp])
    def test_pause_clock_resume_excludes_paused_wall_time(self):
        self.load();self.program.start();self.clock.advance(.5);self.program.pause();self.clock.advance(100);self.program.poll();self.assertEqual(self.state['fps'],120);self.assertEqual(self.program.elapsed(),.5);self.program.resume();self.clock.advance(.5);self.program.poll();self.drain();self.assertEqual(self.state['fps'],60)
    def test_manual_override_does_not_cancel_running_program(self):
        self.load([{'at_s':0,'fps':60},{'at_s':2,'fps':30}]);self.program.start();self.drain();self.engine.request({'fps':120});self.assertEqual(self.program.state,'running');self.clock.advance(2);self.program.poll();self.drain();self.assertEqual(self.state['fps'],30)
    def test_manual_override_while_paused_persists_until_relevant_event(self):
        self.load([{'at_s':1,'preview':'roi'},{'at_s':2,'fps':30}]);self.program.start();self.program.pause();self.engine.request({'fps':60});self.program.resume();self.clock.advance(1);self.program.poll();self.drain();self.assertEqual(self.state['fps'],60);self.clock.advance(1);self.program.poll();self.drain();self.assertEqual(self.state['fps'],30)
    def test_stop_keeps_current_state_and_prevents_future_events(self):
        self.load();self.program.start();self.program.stop();self.clock.advance(5);self.program.poll();self.assertEqual(self.state['fps'],120);self.assertEqual(self.program.state,'stopped')
    def test_late_events_coalesced_latest_per_field_and_reported(self):
        self.load([{'at_s':1,'fps':60},{'at_s':2,'recording':'roi'},{'at_s':3,'fps':30}]);self.program.start();self.clock.advance(4);self.program.poll();self.drain();self.assertEqual(len(self.applied),1);self.assertEqual(self.state['fps'],30);self.assertEqual(self.state['recording'],'roi');self.assertEqual(len(self.applied[0]['provenance']['events']),3);self.assertEqual(self.applied[0]['provenance']['request_seen_at_s'],4);self.assertEqual(sum(k=='program_event_coalesced' for k,d in self.log),2)
    def test_failure_stops_future_program_transitions(self):
        self.load([{'at_s':0,'fps':60},{'at_s':2,'fps':30}]);self.engine.apply=lambda *a:(_ for _ in ()).throw(RuntimeError('source failed'));self.program.start();self.drain();self.assertEqual(self.program.state,'failed');self.clock.advance(5);self.program.poll();self.assertEqual(self.program.index,1)
    def test_logger_failure_does_not_break_pause_stop_or_cleanup(self):
        self.program.callback=lambda *a,**k:(_ for _ in ()).throw(OSError('disk log failed'));self.load();self.program.start();self.program.pause();self.program.resume();self.program.stop();self.assertEqual(self.program.state,'stopped')
    def test_unloaded_program_cannot_start_after_stop(self):
        self.program.stop()
        with self.assertRaises(RuntimeError):self.program.start()
    def test_program_revalidated_at_start(self):
        self.load();self.engine.validate=lambda v:(_ for _ in ()).throw(ValueError('ROI or exposure changed'))
        with self.assertRaises(ValueError):self.program.start()
        self.assertEqual(self.program.state,'loaded')
    def test_monotonic_clock_independent_of_wall_clock(self):
        self.load();self.program.start()
        with patch('time.time',return_value=-100000):self.clock.advance(1);self.program.poll();self.drain()
        self.assertEqual(self.state['fps'],60)


class EngineTests(unittest.TestCase):
    def test_bounded_pending_queue_coalesces_and_serializes(self):
        entered=threading.Event();release=threading.Event();calls=[];logs=[];state=dict(fps=120,recording='fov',preview='follow')
        def apply(v,info):
            calls.append((v,info));entered.set()
            if len(calls)==1:self.assertTrue(release.wait(2))
            state.update(v)
        e=TransitionEngine(validate,apply,lambda:state,lambda k,**d:logs.append((k,d)))
        try:
            first=e.request({'fps':60},wait=False);self.assertTrue(entered.wait(2))
            superseded=e.request({'recording':'roi'},wait=False);last=e.request({'fps':30,'preview':'fov'},source='program',wait=False)
            self.assertEqual(e.status()['pending'],1);self.assertEqual(superseded.outcome,'coalesced');self.assertIsNone(superseded.result());release.set();first.result(2);last.result(2)
            self.assertEqual(len(calls),2);self.assertEqual(state,dict(fps=30,recording='roi',preview='fov'));self.assertTrue(any(k=='transition_coalesced' for k,d in logs))
        finally:release.set();e.close(2)
    def test_hard_apply_failure_discards_pending_without_apply(self):
        entered=threading.Event();release=threading.Event();calls=[]
        def fail(v,i):calls.append(v);entered.set();release.wait(2);raise RuntimeError('finalization failed')
        e=TransitionEngine(validate,fail,lambda:{},lambda *a,**k:None)
        try:
            f=e.request({'fps':60},wait=False);self.assertTrue(entered.wait(2));g=e.request({'fps':30},wait=False);release.set()
            with self.assertRaises(RuntimeError):f.result(2)
            with self.assertRaisesRegex(RuntimeError,'prior transition'):g.result(2)
            self.assertEqual(len(calls),1)
        finally:release.set();e.close(2)
    def test_program_stop_cancels_queued_program_but_retains_manual_fields(self):
        entered=threading.Event();release=threading.Event();state=dict(fps=120,recording='fov',preview='follow');calls=[]
        def apply(v,i):
            calls.append(v)
            if len(calls)==1:entered.set();release.wait(2)
            state.update(v)
        e=TransitionEngine(validate,apply,lambda:state,lambda *a,**k:None)
        try:
            first=e.request({'fps':60},wait=False);self.assertTrue(entered.wait(2))
            e.request({'recording':'roi'},wait=False);pending=e.request({'fps':30},source='program',wait=False)
            e.cancel_pending('program');self.assertEqual(pending.outcome,'cancelled');release.set();first.result(2)
            with e.cv:
                while e.active or e.pending:e.cv.wait(2)
            self.assertEqual(state['fps'],60);self.assertEqual(state['recording'],'roi');self.assertEqual(calls[-1],{'recording':'roi'})
        finally:release.set();e.close(2)
    def test_validation_precedes_apply_or_queue_mutation(self):
        calls=[];e=TransitionEngine(validate,lambda v,i:calls.append(v),lambda:{},lambda *a,**k:None)
        try:
            with self.assertRaises(ValueError):e.request({'fps':111})
            self.assertIsNone(e.thread);self.assertEqual(calls,[])
        finally:e.close(2)
    def test_diagnostic_failure_does_not_strand_worker(self):
        e=TransitionEngine(validate,lambda v,i:None,lambda:{},lambda *a,**k:(_ for _ in ()).throw(OSError('event disk failed')))
        try:e.request({'fps':60});self.assertIsNone(e.status()['active'])
        finally:e.close(2)


class TransitionSessionTests(unittest.TestCase):
    def session(self,tmp,extra=()):
        a=arguments(['--output',str(Path(tmp)/'session'),'--synthetic','--width','160','--height','100','--fps','120','--preview','on','--startup-warmup-seconds','.05','--analysis','off',*extra])
        a.roi_config=create_roi(160,100,20,10,80,60,arbitrary_dimensions=True,adjustment='none');s=Session(a)
        try:s.open();return s
        except BaseException:s.close();raise
    def armed(self,s):
        until=time.monotonic()+3
        while s.gate.state=='ARMING' and time.monotonic()<until:s.wait(.02,'arming')
        self.assertEqual(s.gate.state,'RECORDING');s.wait(.15,'record')
    def geometry_pts(self,s,r,width,fps):
        self.assertEqual(r['session_status'],'completed');self.assertEqual(r['source_fps_requested'],fps);self.assertEqual(r['source_fps_verified'],fps);self.assertEqual(r['spatial']['recorded_width'],width)
        pts=(s.directory/(r['name']+'.pts')).read_text().splitlines();self.assertEqual(float(pts[1]),0);self.assertEqual(len(pts)-1,r['accepted_packets']);self.assertIsNone(r['integrity']['missing_frames'])
        stream=json.loads(subprocess.check_output(['ffprobe','-v','error','-select_streams','v:0','-show_entries','stream=width,height','-of','json',str(s.directory/(r['name']+'.mkv'))]))['streams'][0];self.assertEqual(stream['width'],width);self.assertEqual(stream['height'],60 if width==80 else 100)
        stamps=list(map(float,pts[1:]));self.assertGreater(len(stamps),1);self.assertAlmostEqual((stamps[-1]-stamps[0])/(len(stamps)-1),1000/fps,delta=1)
    def test_manual_fps_active_creates_new_clip_preserves_logical_readiness(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                owner=s.process.pid;ready=s.readiness.summary();s.start_recording('one');self.armed(s);r1=s.engine.request({'fps':60});self.armed(s);r2=s.gate.stop()
                self.geometry_pts(s,r1,160,120);self.geometry_pts(s,r2,160,60);self.assertNotEqual(owner,s.process.pid);self.assertEqual(len(s.summary['controlled_owner_history']),1);self.assertEqual(r2['readiness']['capture_generation'],ready['capture_generation']);self.assertEqual(r2['readiness']['startup_warmup_seconds_actual'],ready['startup_warmup_seconds_actual']);self.assertTrue(r2['readiness']['mode_settle_applied']);self.assertEqual(r2['started_by'],'manual');self.assertIsNotNone(r2['transition']['first_new_mode_frame_monotonic_s'])
            finally:s.close()
    def test_combined_program_fixture_manual_override_and_preview_no_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                clock=Clock();s.program.clock=clock;p=Path(tmp)/'program.json';p.write_text(json.dumps({'version':1,'events':[{'at_s':1,'fps':60,'recording':'roi','preview':'fov'},{'at_s':3,'preview':'follow'},{'at_s':5,'fps':30,'recording':'fov'}]}));s.program.load(p);s.program.start();s.start_recording('one');self.armed(s);clock.advance(1);s.program.poll()
                with s.engine.cv:
                    while s.engine.active or s.engine.pending:s.engine.cv.wait(20)
                self.armed(s);s.program.poll();self.assertEqual(len(s.gate.records),1);self.assertEqual(s.spatial.recording_mode,'roi');self.assertEqual(s.spatial.preview_mode,'fov');owner=s.process.pid;active=s.gate.active;generation=s.readiness.generation
                s.set_preview_mode('roi');clock.advance(2);s.program.poll()
                with s.engine.cv:
                    while s.engine.active or s.engine.pending:s.engine.cv.wait(5)
                self.assertIs(s.gate.active,active);self.assertEqual(s.spatial.preview_mode,'follow');self.assertEqual(s.process.pid,owner);self.assertEqual(s.readiness.generation,generation)
                clock.advance(3);s.program.poll()
                with s.engine.cv:
                    while s.engine.active or s.engine.pending:s.engine.cv.wait(20)
                self.armed(s);s.program.poll();r=s.gate.stop();self.assertEqual(len(s.gate.records),3)
                for result,w,f in zip(s.gate.records,(160,80,160),(120,60,30)):self.geometry_pts(s,result,w,f)
                self.assertEqual(r['started_by'],'program');self.assertEqual(r['transition']['provenance']['program_hash'],s.program.identity['sha256']);self.assertEqual(r['transition']['event_timings'][0]['scheduled_at_s'],5);self.assertEqual(r['transition']['lateness_s'],1);self.assertEqual(s.program.state,'completed')
            finally:s.close()
    def test_same_fps_no_boundary_or_owner_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.start_recording('one');self.armed(s);owner=s.process.pid;active=s.gate.active;ready=s.readiness.summary();self.assertIsNone(s.engine.request({'fps':120}));self.assertIs(s.gate.active,active);self.assertEqual(s.process.pid,owner);self.assertEqual(s.readiness.summary(),ready);self.assertEqual(s.gate.records,[]);s.gate.stop()
            finally:s.close()
    def test_unsupported_fps_and_manual_exposure_fail_before_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.start_recording('one');self.armed(s);active=s.gate.active;owner=s.process.pid
                with self.assertRaises(ValueError):s.engine.request({'fps':119})
                s.args.settings={'exposure':{'auto':False,'exposure_ms':10}}
                with self.assertRaisesRegex(ValueError,'exposure'):s.engine.request({'fps':200})
                self.assertIs(s.gate.active,active);self.assertEqual(s.process.pid,owner);s.args.settings={'exposure':{'auto':True}};self.assertEqual(s.validate_transition({'fps':200})['fps'],200);s.gate.stop()
            finally:s.close()
    def test_failed_finalization_blocks_fps_apply_and_next_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.start_recording('one');self.armed(s);owner=s.process.pid;stop=s.gate.stop
                def failed():r=stop();r['session_status']='failed';return r
                with patch.object(s.gate,'stop',side_effect=failed),patch.object(s,'change_fps') as change:
                    with self.assertRaisesRegex(RuntimeError,'finalization failed'):s.engine.request({'fps':60})
                    change.assert_not_called()
                self.assertIsNone(s.gate.active);self.assertEqual(s.process.pid,owner);self.assertEqual(s.args.fps,120)
            finally:s.close()
    def test_roi_reload_rejected_during_transition_without_partial_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                before=s.spatial.summary()
                with s.engine.cv:s.engine.active={'id':99}
                with self.assertRaisesRegex(RuntimeError,'transition'):s.load_roi('not-opened.json')
                self.assertEqual(s.spatial.summary(),before)
            finally:
                with s.engine.cv:s.engine.active=None
                s.close()
    def test_idle_fps_change_does_not_start_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                generation=s.readiness.generation;s.engine.request({'fps':60});self.assertEqual(s.gate.state,'OPEN_PREVIEW');self.assertIsNone(s.gate.active);self.assertEqual(s.gate.records,[]);self.assertEqual(s.readiness.generation,generation)
            finally:s.close()
    def test_controlled_open_reuses_shared_fixed_fps_controls_and_mode_verification(self):
        from copy import copy
        from vrecorder.session import capture_command
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.args.synthetic=False;s.camera={'device':'/dev/video0'};s.args.camera=s.camera;s.mode=(160,100,'MJPG',120);s.args.mode=s.mode
                s.args.settings={'resolution':{'width':160,'height':100},'stream':{'fourcc':'MJPG','fps':120},'exposure':{'auto':True}}
                s.available_fps=[30,60,120];modes=[{'width':160,'height':100,'pixel_format':'MJPG','fps':[30,60,120]}]
                def synthetic_capture(a,*fds):clone=copy(a);clone.synthetic=True;return capture_command(clone,*fds)
                with patch('camera_shared.backends.usb.controls.CameraControls') as adapter,patch('camera_shared.backends.usb.camera_usb.get_modes',return_value=modes),patch('camera_shared.backends.usb.camera_usb.get_controls',return_value={'exposure_dynamic_framerate':{'value':0}}),patch('vrecorder.config.prepare_controls',return_value=[('exposure_dynamic_framerate',0)]),patch('vrecorder.config.verify_live',return_value={'stream':{'fps':60}}) as verify,patch('vrecorder.session.capture_command',side_effect=synthetic_capture),patch('vrecorder.session.snapshot'):
                    adapter.return_value.notices.return_value=[];adapter.return_value.diagnostics.return_value={}
                    s.engine.request({'fps':60});self.assertTrue(all(c.kwargs.get('fixed_fps') for c in adapter.call_args_list));adapter.return_value.apply.assert_called_once();self.assertTrue(adapter.return_value.apply.call_args.args[0]['exposure']['auto']);self.assertEqual(s.summary['requested_controls']['exposure_dynamic_framerate'],0);verify.assert_called_once_with(s.camera,(160,100,'MJPG',60),[('exposure_dynamic_framerate',0)])
            finally:s.close()
    def test_warning_finalization_allows_next_transition_clip(self):
        from vrecorder.integrity import WARNINGS
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                s.start_recording('one');self.armed(s);stop=s.gate.stop
                def warning():r=stop();r['session_status']=WARNINGS;return r
                with patch.object(s.gate,'stop',side_effect=warning):s.engine.request({'recording':'roi'})
                self.armed(s);self.assertEqual(len(s.gate.records),1);self.assertEqual(s.gate.active[1]['spatial']['recorded_width'],80);s.gate.stop()
            finally:s.close()
    def test_terminal_fps_program_commands_use_common_engine(self):
        import contextlib,io
        from types import SimpleNamespace
        from vrecorder.session_cli import run_ui
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                p=Path(tmp)/'program.json';p.write_text(json.dumps({'version':1,'events':[{'at_s':10,'fps':30}]}))
                commands=f'fps 60\nprogram load "{p}"\nprogram start\nprogram pause\nprogram resume\nprogram stop\nstatus\nclose\n';out=io.StringIO()
                with patch('vrecorder.session_cli.select.select',return_value=([True],[],[])),patch('vrecorder.session_cli.sys.stdin',io.StringIO(commands)),contextlib.redirect_stdout(out):run_ui(s,SimpleNamespace(auto_record=False),None)
                with s.engine.cv:
                    while s.engine.active or s.engine.pending:s.engine.cv.wait(20)
                self.assertEqual(s.args.fps,60);self.assertEqual(s.program.state,'stopped');self.assertIn('FPS transition requested: 60',out.getvalue());self.assertNotIn('Command error',out.getvalue());self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_controlled_backend_failure_stops_session_no_new_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                with patch.object(s,'open',side_effect=RuntimeError('readback failed')):
                    with self.assertRaisesRegex(RuntimeError,'readback'):s.engine.request({'fps':60})
                self.assertIsNotNone(s.gate.owner_error);self.assertEqual(s.gate.state,'FAILED');self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_source_failure_overrides_program_and_future_requests(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp)
            try:
                p=Path(tmp)/'program.json';p.write_text(json.dumps({'version':1,'events':[{'at_s':10,'fps':60}]}));s.program.load(p);s.program.start();s.gate.source_failed('broker died')
                with self.assertRaises(RuntimeError):s.wait(.01,'failed')
                self.assertEqual(s.program.state,'failed')
                with self.assertRaises(RuntimeError):s.engine.request({'fps':60})
                self.assertIsNone(s.gate.active)
            finally:s.close()
    def test_event_log_failure_still_closes_program_and_session(self):
        with tempfile.TemporaryDirectory() as tmp:
            s=self.session(tmp);p=Path(tmp)/'program.json';p.write_text(json.dumps({'version':1,'events':[{'at_s':10,'fps':60}]}));s.program.load(p);s.program.start();owner=s.process
            s.program.callback=lambda *a,**k:(_ for _ in ()).throw(OSError('log write error'));s.close();self.assertTrue(s.closed);self.assertIsNotNone(owner.poll());self.assertEqual(s.gate.state,'CLOSED')


if __name__=='__main__':unittest.main()
