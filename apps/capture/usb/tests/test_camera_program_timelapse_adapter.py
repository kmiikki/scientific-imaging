"""Fake-clock Phase 4 binding tests; no physical camera or sleeps."""
import csv
from decimal import Decimal
from fractions import Fraction
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from capture_common.clock import SessionClock
from capture_common.program.runtime_model import State, TriggerOccurrence
from tlcam.program_adapter import TimelapseProgramAdapter, TimelapseProfile
from tlcam.scheduler import Scheduler
from tlcam.events import parse_command
import test_runtime as runtime_fixture


def phase(id='a',capture=True,interval=2,to=None,when=None,events=None):
    p={'id':id,'capture':capture,'transitions':[],'settings':{} if interval is None else {'interval_s':interval}}
    if when:p['transitions']=[{'id':'edge-'+id,'to':to,'priority':0,'when':when}]
    if events:p['events']=events
    return p


def plan(phases=None,triggers=None,domain='timelapse',profile='timelapse.v1'):
    phases=phases or [phase()]
    return dict(format='camera-program',version=1,id='experiment',capture_domain=domain,profile=profile,
                entry_phase=phases[0]['id'],phases=phases,triggers=triggers or [])


class Time:
    def __init__(self):self.value=0
    def ns(self):return self.value
    def counter(self):return self.value/1e9
    def add(self,sec):self.value+=int(Fraction(str(sec))*1e9)


class Storage:
    def __init__(self):self.document={'session':{}};self.events=[];self.writes=0;self.error=False
    def _json(self):
        if self.error:raise OSError('metadata EIO')
        self.writes+=1
    def event(self,*a,**kw):self.events.append((a,kw))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.path=Path(self.tmp.name)/'p.json'
        self.time=Time();self.clock=SessionClock(counter=self.time.counter,wall=lambda:1000)
        self.m=Scheduler(2);self.storage=Storage();self.settings={'schedule':None,'detection':{'enabled':False,'disabled':False}}
        self.health=True
        self.a=TimelapseProgramAdapter(self.m,self.settings,self.storage,self.clock,
                                       healthy=lambda:self.health,monotonic_ns=self.time.ns,id_factory=lambda:'execution')
    def tearDown(self):self.tmp.cleanup()
    def load(self,p=None):
        self.path.write_text(json.dumps(p or plan()))
        return self.a.load(self.path)
    def start(self,p=None):self.load(p);self.a.start();self.a.poll()
    def step(self,t):self.time.add(t);self.a.poll()
    def cycle(self,cost=.1):
        x=self.m.begin(self.clock.now());self.assertIsNotNone(x)
        self.time.add(cost);self.m.finish(self.clock.now());return x
    def state(self):return self.a.coordinator.snapshot().state
    def two(self,c1=True,c2=True,i1=2,i2=2):
        return plan([phase('a',c1,i1,'b',{'after_s':5}),phase('b',c2,i2)])

    def test_load_pure_preflight_then_disabled(self):
        self.load();self.assertEqual(self.state(),State.LOADED);self.assertIsNone(self.m.next_capture)
    def test_initial_true_requires_poll_receipt(self):
        self.load();self.a.start();self.assertEqual(self.state(),State.TRANSITIONING)
        self.assertIsNone(self.m.next_capture);self.a.poll();self.assertEqual(self.state(),State.ACTIVE)
        self.assertEqual(self.m.normal.origin,0)
    def test_initial_false_no_grid(self):
        self.start(plan([phase(capture=False,interval=None)]));self.assertIsNone(self.m.grid)
    def test_profile_domain_mismatch(self):
        with self.assertRaises(ValueError):self.load(plan(domain='video'))
    def test_profile_missing_interval(self):
        with self.assertRaises(ValueError):self.load(plan([phase(interval=None)]))
    def test_profile_unknown_field(self):
        p=plan();p['phases'][0]['settings']['fps']=30
        with self.assertRaises(ValueError):self.load(p)
    def test_profile_zero_interval(self):
        with self.assertRaises(ValueError):self.load(plan([phase(interval=0)]))
    def test_profile_bool_interval(self):
        with self.assertRaises(ValueError):self.load(plan([phase(interval=True)]))
    def test_profile_no_interval_ramps(self):
        p=plan();p['phases'][0]['ramps']=[dict(id='r',type='values',parameter='interval_s',start_s=1,hold_s=1,values=[1,2])]
        with self.assertRaises(ValueError):self.load(p)
    def test_legacy_schedule_exclusion(self):
        self.settings['schedule']={'events':[]}
        with self.assertRaisesRegex(ValueError,'mutually exclusive'):self.load()
    def test_motion_execution_explicitly_deferred(self):
        with self.assertRaisesRegex(ValueError,'DEFERRED'):self.load(plan(triggers=[dict(id='m',source='motion')]))
    def test_legacy_motion_exclusion(self):
        self.m.queue(0,'motion_start',interval=1);self.m.advance(0)
        with self.assertRaises(ValueError):self.load()
    def test_manual_pending_exclusion(self):
        self.m.queue(0,'capture');self.m.advance(0)
        with self.assertRaises(ValueError):self.load()
    def test_source_unhealthy_preflight(self):
        self.health=False
        with self.assertRaises(ValueError):self.load()
    def test_rejected_load_preserves_grid(self):
        old=self.m.normal
        with self.assertRaises(ValueError):self.load(plan([phase(interval=0)]))
        self.assertIs(self.m.normal,old);self.assertIsNone(self.a.plan)
    def test_true_true_same_fresh_grid(self):
        self.start(self.two());old=self.m.normal;self.step(5)
        self.assertIsNot(self.m.normal,old);self.assertEqual(self.m.normal.origin,5)
        self.assertEqual(self.a.coordinator.snapshot().phase_generation,2)
    def test_true_true_changed_interval(self):
        self.start(self.two(i2=1));self.step(5);self.assertEqual(self.m.current,1);self.assertEqual(self.m.normal.origin,5)
    def test_true_false_disables(self):
        self.start(self.two(c2=False,i2=None));self.step(5);self.assertIsNone(self.m.next_capture)
    def test_false_true_fresh_grid(self):
        self.start(self.two(c1=False,i1=None));self.step(7);self.assertEqual(self.m.normal.origin,7)
    def test_false_false_no_grid(self):
        self.start(self.two(False,False,None,None));self.step(6);self.assertIsNone(self.m.grid);self.assertEqual(self.m.saved,0)
    def test_no_idle_debt(self):
        self.start(plan([phase('a',False,None,'b',{'after_s':100}),phase('b',True,2)]))
        self.step(105);self.cycle();self.assertEqual(self.m.saved,1);self.assertEqual(self.m.dropped,0)
        self.assertEqual(self.m.cycle,1);self.assertGreater(self.m.next_capture,105)
    def test_no_catchup_after_wait(self):
        self.start(self.two(False,True,None,1));self.step(50);self.cycle()
        self.assertIsNone(self.m.begin(self.clock.now()));self.assertEqual(self.m.saved,1)
    def test_protected_cycle_finishes_before_boundary(self):
        self.start(self.two());a=self.m.begin(0);self.time.add(6);self.a.poll()
        self.assertEqual(self.state(),State.ACTIVE);self.assertIs(self.m.attempt,a)
        self.m.finish(6);self.a.poll();self.assertEqual(self.m.saved,1);self.assertEqual(self.m.normal.origin,6)
    def test_no_cycle_after_exit_committed(self):
        self.start(self.two(c2=False,i2=None));self.step(5);self.assertIsNone(self.m.begin(5))
    def event_plan(self,value=1):
        return plan([phase(events=[dict(id='cadence',after_s=3,set={'interval_s':value})])])
    def test_interval_event_apply_resets_grid(self):
        self.start(self.event_plan());self.step(3);self.assertEqual(self.m.current,1);self.assertEqual(self.m.normal.origin,3)
        self.assertEqual(self.a.coordinator.snapshot().phase_generation,1)
    def test_same_interval_event_existing_reset_semantics(self):
        self.start(self.event_plan(2));old=self.m.normal;self.step(3)
        self.assertIsNot(self.m.normal,old);self.assertEqual(self.m.normal.origin,3)
    def test_event_receipt_waits_protected_finish(self):
        self.start(self.event_plan());self.m.begin(0);self.step(3)
        self.assertIsNone(self.a.coordinator.snapshot().active_operation);self.assertEqual(self.m.current,2)
        self.m.finish(3);self.a.poll();self.assertIsNone(self.a.coordinator.snapshot().active_operation)
    def test_event_apply_failure(self):
        self.start(self.event_plan())
        with patch.object(self.a,'_apply_interval',side_effect=RuntimeError('apply failure')):self.step(3)
        self.assertEqual(self.state(),State.FAILED);self.assertIsNone(self.m.grid)
    def test_noncapture_event_never_enables_saving(self):
        self.start(plan([phase(capture=False,events=[dict(id='i',after_s=1,set={'interval_s':1})])]))
        self.step(1);self.assertEqual(self.m.current,1);self.assertIsNone(self.m.next_capture)
    def test_after_exact_boundary(self):
        self.start(self.two());self.step('4.999');self.assertEqual(self.a.status()['phase_id'],'a')
        self.step('.001');self.assertEqual(self.a.status()['phase_id'],'b')
    def test_absolute_deadline(self):
        self.start(plan([phase('a',True,2,'b',{'at_program_s':3}),phase('b',False,None)]))
        self.step(3);self.assertEqual(self.a.status()['phase_id'],'b')
    def test_expired_skip_creates_no_capture_grid(self):
        p=plan([phase('a',False,None,'b',{'after_s':1}),phase('b',True,1,'c',{'at_program_s':2}),phase('c',False,None)])
        self.start(p);tid=self.m.timing_id;self.step(3);self.assertEqual(self.a.status()['phase_id'],'c')
        self.assertEqual(self.m.timing_id,tid);self.assertEqual(self.m.saved,0)
    def test_indefinite_phase_no_completion(self):
        self.start();self.step(100);self.assertEqual(self.state(),State.ACTIVE)
    def test_normal_completion_receipt(self):
        self.start(plan([phase(when={'after_s':3})]));self.step(3)
        self.assertEqual(self.state(),State.COMPLETED);self.assertIsNone(self.m.grid)
    def test_pause_freezes_logical_not_capture(self):
        self.start(self.event_plan());self.a.pause();s=self.a.coordinator.snapshot();self.time.add(4)
        self.cycle();self.a.poll();self.assertEqual(self.state(),State.PAUSED);self.assertEqual(self.m.saved,1)
        self.assertEqual(self.a.coordinator.snapshot().program_elapsed_s,s.program_elapsed_s);self.assertEqual(self.m.current,2)
    def test_resume_same_generation(self):
        self.start();self.step(1);self.a.pause();self.step(10);self.a.resume()
        self.assertEqual(self.a.coordinator.snapshot().phase_generation,1);self.assertEqual(self.a.coordinator.snapshot().phase_elapsed_s,1)
    def test_pause_busy_protected_cycle(self):
        self.start();self.m.begin(0)
        with self.assertRaises(ValueError):self.a.pause()
    def test_stop_active_needs_receipt(self):
        self.start();self.a.stop();self.assertEqual(self.state(),State.STOPPING);self.a.poll()
        self.assertEqual(self.state(),State.STOPPED);self.assertIsNone(self.m.grid)
    def test_stop_noncapture(self):
        self.start(plan([phase(capture=False,interval=None)]));self.a.stop();self.a.poll();self.assertEqual(self.state(),State.STOPPED)
    def test_stop_protected_cycle(self):
        self.start();x=self.m.begin(0);self.a.stop();self.a.poll();self.assertIs(self.m.attempt,x)
        self.time.add(1);self.m.finish(1);self.a.poll();self.assertEqual(self.state(),State.STOPPED);self.assertEqual(self.m.saved,1)
    def test_stop_during_target_apply_fences_gate(self):
        self.start(self.two());original=self.a._apply_interval
        def apply(v):original(v);self.a.stop()
        with patch.object(self.a,'_apply_interval',side_effect=apply):self.step(5)
        self.assertIsNone(self.m.next_capture);self.a.poll();self.assertEqual(self.state(),State.STOPPED)
        self.assertEqual(self.a.coordinator.snapshot().phase_generation,1)
    def test_failure_during_target_apply_fences_gate(self):
        self.start(self.two());original=self.a._apply_interval
        def apply(v):original(v);self.a.fail('fatal')
        with patch.object(self.a,'_apply_interval',side_effect=apply):self.step(5)
        self.assertEqual(self.state(),State.FAILED);self.assertIsNone(self.m.grid)
    def test_source_failure_blocks_target(self):
        self.start(self.two());self.health=False;self.step(5);self.assertEqual(self.state(),State.FAILED)
    def test_terminal_failure_no_later_phase(self):
        self.start(self.two());self.a.fail('fatal');self.step(10)
        self.assertEqual(self.state(),State.FAILED);self.assertEqual(self.a.status()['phase_id'],'a')
    def test_entry_apply_failure(self):
        self.load();self.a.start()
        with patch.object(self.a,'_apply_interval',side_effect=RuntimeError('apply')):self.a.poll()
        self.assertEqual(self.state(),State.FAILED)
    def test_metadata_failure_is_failed(self):
        self.start();self.storage.error=True;self.a.stop();self.a.poll();self.assertEqual(self.state(),State.FAILED)
    def test_cleanup_failure(self):
        self.start();self.a.stop()
        with patch.object(self.a,'_apply',side_effect=RuntimeError('cleanup')):self.a.poll()
        self.assertEqual(self.state(),State.FAILED);self.assertIsNone(self.m.grid)
    def manual(self):
        return plan([phase('a',False,None,'b',{'trigger':'go'}),phase('b',True,1)],triggers=[dict(id='go',source='manual')])
    def test_manual_only_requests_no_direct_jump(self):
        self.start(self.manual());self.a.trigger('go');self.assertEqual(self.a.status()['phase_id'],'a');self.a.poll()
        self.assertEqual(self.a.status()['phase_id'],'b');self.assertEqual(self.m.normal.origin,0)
    def test_unknown_trigger_rejected(self):
        self.start(self.manual())
        with self.assertRaises(ValueError):self.a.trigger('unknown')
    def test_paused_trigger_rejected(self):
        self.start(self.manual());self.a.pause()
        with self.assertRaises(ValueError):self.a.trigger('go')
    def test_stale_generation_rejected(self):
        self.start(self.manual());self.a.trigger('go');self.a.poll();s=self.a.coordinator.snapshot()
        result=self.a.coordinator.submit_trigger(TriggerOccurrence('late',s.execution_id,1,'go','manual',self.time.ns(),'a'))
        self.assertFalse(result.accepted)
    def test_image_provenance_identity(self):
        self.start();self.m.begin(0);context=self.a.image_context()
        self.assertEqual(context['phase_id'],'a');self.assertEqual(context['phase_generation'],1)
        self.assertEqual(context['execution_id'],'execution');self.assertEqual(Decimal(context['grid_origin_s']),0)
        self.assertEqual(context['number'],1);self.assertTrue(context['source_sha256'])
    def test_multiple_phases_provenance(self):
        self.start(self.two());old=self.a.image_context();self.step(5);new=self.a.image_context()
        self.assertNotEqual(old['phase_generation'],new['phase_generation']);self.assertEqual(old['execution_id'],new['execution_id'])
    def test_event_origins_preserved(self):
        self.start(self.event_plan());self.step(3);context=self.a.image_context()
        self.assertEqual(context['latest_request']['event_origins'][0]['id'],'cadence')
    def test_session_metadata_written(self):
        self.start();self.assertEqual(self.storage.document['session']['camera_program']['state'],'ACTIVE')
    def test_diagnostic_failure_does_not_block_cleanup(self):
        self.start()
        with patch.object(self.storage,'event',side_effect=OSError('log')):self.a.close()
        self.assertEqual(self.state(),State.STOPPED);self.assertIsNone(self.m.grid)
    def test_close_no_dangling_request(self):
        self.load();self.a.start();self.a.close()
        self.assertEqual(self.state(),State.STOPPED);self.assertIsNone(self.a.coordinator.snapshot().active_operation)
    def test_closed_adapter_no_restart(self):
        self.start();self.a.close()
        with self.assertRaises(ValueError):self.load()
    def test_terminal_requires_reload(self):
        self.start();self.a.stop();self.a.poll()
        with self.assertRaises(ValueError):self.a.start()
        self.load();self.a.start();self.a.poll();self.assertEqual(self.state(),State.ACTIVE)
    def test_cli_explicit_namespace(self):
        for c in ('start','pause','resume','stop','status'):self.assertEqual(parse_command('camera-program '+c).data['command'],c)
        self.assertEqual(parse_command('camera-program load "a b.json"').data['path'],'a b.json')
        self.assertEqual(parse_command('trigger go').data['name'],'go')
    def test_cli_invalid_arguments(self):
        for c in ('camera-program','camera-program load','trigger','camera-program start extra'):
            with self.subTest(c=c),self.assertRaises(ValueError):parse_command(c)

    def test_cli_delayed_context_not_rebound_to_next_phase(self):
        self.start(self.manual());context=self.a.ingress_context()
        self.a.trigger('go');self.a.poll()
        with self.assertRaisesRegex(ValueError,'stale_generation'):
            self.a.trigger('go',context=context,received_ns=self.time.ns())
    def test_terminal_only_enqueues_bound_immutable_context(self):
        from tlcam.terminal import Terminal
        terminal=Terminal(False,stream=io.StringIO())
        terminal.set_program_context(('execution','a',1,'ACTIVE'))
        event=terminal.parse_command('trigger go')
        terminal.set_program_context(('execution','b',2,'ACTIVE'))
        self.assertEqual(event.data['program_context'],('execution','a',1,'ACTIVE'))
        self.assertIsInstance(event.data['received_monotonic_ns'],int)
    def test_trigger_without_ingress_context_rejected(self):
        self.start(self.manual())
        with self.assertRaises(ValueError):self.a.trigger('go',context=None)
    def test_stop_loaded_cleanup_receipt(self):
        self.load();self.a.stop();self.a.poll();self.assertEqual(self.state(),State.STOPPED)
    def test_failure_pending_protected_request_close_releases_bookkeeping(self):
        self.start(self.two());self.m.begin(0);self.step(6);self.a.coordinator.advance();self.a.fail('terminal failure')
        self.m.finish(6);self.a.close()
        self.assertEqual(self.state(),State.FAILED)
        self.assertIsNone(self.a.coordinator.snapshot().active_operation)
    def test_save_gate_masked_during_apply(self):
        self.start(self.two());original=self.a._apply_interval;seen=[]
        def apply(v):
            original(v);seen.append(self.m.next_capture);self.a.stop()
        with patch.object(self.a,'_apply_interval',side_effect=apply):self.step(5)
        self.assertEqual(seen,[None]);self.assertIsNone(self.m.next_capture)

    def test_exit_wins_events_deferred_by_protected_cycle(self):
        p=plan([phase('a',True,2,'b',{'after_s':5},events=[dict(id='old',after_s=3,set={'interval_s':1})]),phase('b',False,None)])
        self.start(p);tid=self.m.timing_id;self.m.begin(0);self.step(3)
        self.time.add(3);self.m.finish(6);self.a.poll()
        self.assertEqual(self.a.status()['phase_id'],'b');self.assertEqual(self.m.timing_id,tid)
        self.assertTrue(any(x.kind=='event_cancelled' for x in self.a.coordinator.snapshot().provenance))
    def test_oversized_apply_error_is_bounded_and_failed(self):
        self.start(self.event_plan())
        with patch.object(self.a,'_apply_interval',side_effect=RuntimeError('x'*5000)):self.step(3)
        self.assertEqual(self.state(),State.FAILED);self.assertIsNone(self.m.next_capture)
        self.assertLessEqual(len(self.a.coordinator.snapshot().failure_reason),4096)

    def test_paused_ingress_not_replayed_at_same_clock_tick(self):
        self.start(self.manual());self.a.pause();context=self.a.ingress_context();self.a.resume()
        with self.assertRaisesRegex(ValueError,'not ACTIVE'):self.a.trigger('go',context=context,received_ns=self.time.ns())

    def test_operator_stop_latch_during_entry_is_not_source_failure(self):
        self.start(self.two());flag=[];self.a.stop_requested=lambda:bool(flag)
        original=self.a._apply_interval
        def apply(v):original(v);flag.append(True)
        with patch.object(self.a,'_apply_interval',side_effect=apply):self.step(5)
        self.assertIsNone(self.m.next_capture);self.a.poll();self.assertEqual(self.state(),State.STOPPED)
        self.assertEqual(self.a.coordinator.snapshot().phase_generation,1)
    def test_operator_stop_latch_fences_noncapture_entry_too(self):
        self.start(self.two(c2=False));flag=[];self.a.stop_requested=lambda:bool(flag)
        original=self.a._apply_interval
        def apply(v):original(v);flag.append(True)
        with patch.object(self.a,'_apply_interval',side_effect=apply):self.step(5)
        self.a.poll();self.assertEqual(self.state(),State.STOPPED)
        self.assertEqual(self.a.coordinator.snapshot().phase_generation,1)


class MainLoopTests(unittest.TestCase):
    def run_loop(self,program,*,commands=None,camera_hook=None,fail=False,reopen=None):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        root=Path(tmp.name);path=root/'program.json';path.write_text(json.dumps(program))
        r=runtime_fixture.resolve(cwd=root,overrides={'camera':{'selector':{'device':'test'},'settings':{
            'resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},
            'exposure':{'auto':False,'exposure_ms':20},'white_balance':{'auto':True}}},
            'capture':{'interval_s':.5,'duration_s':10},'preview':{'enabled':False},'output':{'format':'png'}})
        vt=runtime_fixture.VirtualTime();clock=SessionClock(counter=vt.now)
        store=runtime_fixture.SessionStorage(r,{},dict(controls={},source='fake'));self.addCleanup(store.close)
        camera=runtime_fixture.FakeCamera(vt,fail=fail)
        if camera_hook:camera_hook(camera,vt)
        schedule=[(0,f'camera-program load {path}'),(0,'camera-program start')]+(commands or [])
        class Terminal:
            echo=False
            def drain(self):
                due=[c for t,c in schedule if t<=clock.now()];schedule[:]=[(t,c) for t,c in schedule if t>clock.now()];return due
            def emit(self,*a,**kw):pass
            def update(self,*a):pass
            def close(self):pass
            def page(self,*a):pass
            def set_echo(self,*a):pass
        from tlcam.runtime import capture_loop
        m=capture_loop(r.settings,camera,store,clock,vt,terminal=Terminal(),reopen=reopen)
        rows=list(csv.DictReader(Path(store.images.full_path).open()))
        return m,store,rows,camera

    def test_real_storage_idle_no_debt_fresh_grid(self):
        p=plan([phase('a',True,1,'idle',{'after_s':2}),phase('idle',False,None,'b',{'after_s':3}),phase('b',True,.5,when={'after_s':2})])
        m,s,rows,c=self.run_loop(p)
        self.assertEqual(m.dropped,0);self.assertTrue(c.closed)
        times=[float(r['time']) for r in rows];self.assertTrue(all(t<2.1 or 5<=t<7.1 for t in times))
        pr=list(csv.DictReader(Path(s.logs['program-images'].full_path).open()))
        contexts=[json.loads(r['camera_program']) for r in pr]
        self.assertEqual({x['phase_id'] for x in contexts},{'a','b'})
        self.assertEqual(len(pr),len(rows));self.assertEqual(json.loads(s.meta_path.read_text())['session']['camera_program']['state'],'COMPLETED')
    def test_live_conflict_rejected_controls_retained(self):
        m,s,rows,c=self.run_loop(plan([phase(interval=1,when={'after_s':3})]),commands=[(.5,'interval .1'),(.5,'capture'),(.5,'preview off')])
        self.assertEqual(len(rows),3);events=Path(s.logs['events'].full_path).read_text()
        self.assertIn('command_rejected',events);self.assertIn('preview off',events)
    def test_manual_wait_with_no_saved_idle_images(self):
        p=plan([phase('wait',False,None,'save',{'trigger':'go'}),phase('save',True,.5,when={'after_s':1})],triggers=[dict(id='go',source='manual')])
        m,s,rows,c=self.run_loop(p,commands=[(3,'trigger go')]);self.assertTrue(rows);self.assertGreaterEqual(float(rows[0]['time']),3)
        self.assertEqual(m.dropped,0)
    def test_pause_capture_continues(self):
        m,s,rows,c=self.run_loop(plan([phase(interval=1,when={'after_s':2})]),commands=[(.5,'camera-program pause'),(3,'camera-program resume')])
        self.assertGreater(len(rows),2);self.assertEqual(s.document['session']['camera_program']['state'],'COMPLETED')
    def test_stop_during_camera_get_finishes_image(self):
        def hook(c,vt):
            orig=c.get
            def get(**kw):v=orig(**kw);vt.stopped=True;return v
            c.get=get
        m,s,rows,c=self.run_loop(plan(),camera_hook=hook);self.assertEqual(m.saved,1)
        self.assertEqual(s.document['session']['camera_program']['state'],'STOPPED')
    def test_terminal_camera_failure_fences_program(self):
        m,s,rows,c=self.run_loop(plan(),fail=True,reopen=lambda:(_ for _ in ()).throw(runtime_fixture.AcquisitionError('failed reopen')))
        self.assertEqual(m.stopped,'camera_failures');self.assertEqual(s.document['session']['camera_program']['state'],'FAILED')
    def test_recoverable_camera_incident_stays_app_local(self):
        holder={}
        def hook(c,vt):
            holder['vt']=vt;orig=c.get;calls=[]
            def get(**kw):
                if not calls:calls.append(1);raise runtime_fixture.AcquisitionError('recoverable')
                return orig(**kw)
            c.get=get
        def reopen():return runtime_fixture.FakeCamera(holder['vt'])
        with patch('tlcam.runtime.settle',return_value={'stable':True,'frames':4}):
            m,s,rows,c=self.run_loop(plan([phase(interval=1,when={'after_s':3})]),camera_hook=hook,reopen=reopen)
        self.assertTrue(rows);self.assertEqual(s.document['session']['camera_program']['state'],'COMPLETED')

    def test_program_cleanup_failure_sets_failed_application_result(self):
        original=TimelapseProgramAdapter._apply
        def apply(adapter,request):
            if request.intent=='stop':raise OSError('cleanup failed')
            return original(adapter,request)
        with patch.object(TimelapseProgramAdapter,'_apply',new=apply):
            m,store,rows,c=self.run_loop(plan())
        self.assertEqual(m.stopped,'camera_program_failed')
        self.assertEqual(store.document['session']['state'],'failed')
        self.assertEqual(store.document['session']['camera_program']['state'],'FAILED')
    def test_application_exit_code_propagates_program_failure(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from contextlib import redirect_stdout
        from tlcam.runtime import run
        with tempfile.TemporaryDirectory() as tmp:
            r=runtime_fixture.resolve(cwd=Path(tmp),overrides={'camera':{'selector':{'device':'test'},'settings':{
                'resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},
                'exposure':{'auto':True},'white_balance':{'auto':True}}},
                'capture':{'auto_start_capture':True},'preview':{'enabled':False}})
            vt=runtime_fixture.VirtualTime();camera=runtime_fixture.FakeCamera(vt)
            camera.info=dict(controls={},source='fake');backend=Mock();backend.name='fake'
            backend.select.return_value={'device':'test'};backend.open.return_value=camera
            machine=SimpleNamespace(stopped='camera_program_failed',saved=0,failed=0,dropped=0)
            with patch('tlcam.runtime.settle',return_value={'stable':True,'frames':4}), \
                 patch('tlcam.runtime.initial_sync'),patch('tlcam.runtime.Terminal'), \
                 patch('tlcam.runtime.capture_loop',return_value=machine),redirect_stdout(io.StringIO()):
                self.assertEqual(run(r,backend=backend),2)

if __name__=='__main__':unittest.main()
