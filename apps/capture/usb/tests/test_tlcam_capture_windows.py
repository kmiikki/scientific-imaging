"""Scientific latest-start contract, using exact grids and fake runtime clocks."""
import csv
import io
import json
from pathlib import Path
import tempfile
import unittest
from decimal import Decimal
from tlcam.capture_timing import CaptureWindow, LagDiagnostics, estimate_capture_budget
from tlcam.scheduler import Scheduler
from capture_common.values import seconds as D
from capture_common.clock import SessionClock
import test_runtime as rt


def scheduler(interval,budget=0,guard='.001',mode='adaptive'):
    s=Scheduler(interval,mode=mode);s.capture_window=CaptureWindow(D(budget),D(guard));return s


class WindowTests(unittest.TestCase):
    def test_normal_jitter_is_on_time(self):
        p=CaptureWindow(0)
        for value in ('0.00008','0.0001','0.00011','0.00009','0.001'):
            self.assertEqual(p.classify(D(value),0,600)['timing_classification'],'ON_TIME')
    def test_tolerance_not_scaled_by_interval(self):
        for interval in ('.1',1,600,3600):
            self.assertEqual(CaptureWindow(0).classify('.0011',0,interval)['timing_classification'],'DELAYED')
    def test_short_interval_half_wins(self):
        p=CaptureWindow('.04','.005');self.assertEqual(p.offset('.1'),D('.05'))
        self.assertEqual(p.classify('.049999',0,'.1')['timing_classification'],'DELAYED')
        self.assertEqual(p.classify('.05',0,'.1')['timing_classification'],'MISSED')
    def test_short_interval_budget_wins(self):
        p=CaptureWindow('.06','.005');self.assertEqual(p.offset('.1'),D('.035'))
        self.assertEqual(p.classify('.034999',0,'.1')['timing_classification'],'DELAYED')
        self.assertEqual(p.classify('.035',0,'.1')['timing_classification'],'MISSED')
    def test_ten_minute_valid_delay(self):
        for late in (30,60,240):
            s=scheduler(600);a=s.begin(late);self.assertEqual(a.scheduled,D(0));self.assertEqual(s.dropped,0)
            s.finish(late+1);s.finalize_wait(late+1);self.assertEqual(s.next_capture,D(600))
    def test_ten_minute_expired_wait_for_original_next(self):
        for late in (300,360,540):
            s=scheduler(600);self.assertIsNone(s.begin(late));self.assertEqual(s.dropped,1)
            self.assertEqual(s.next_capture,D(600));self.assertEqual(s.normal.origin,D(0))
            a=s.begin(600);self.assertEqual(a.cycle,2);self.assertEqual(a.scheduled,D(600))
    def test_hour_one_minute_valid(self):
        s=scheduler(3600);a=s.begin(60);self.assertEqual(a.cycle,1)
        d=s.capture_window.classify(a.start,a.scheduled,3600)
        self.assertEqual(d['timing_classification'],'DELAYED');self.assertEqual(Decimal(d['relative_lateness']),D(1)/60)
    def test_hour_half_interval_expired(self):
        s=scheduler(3600);self.assertIsNone(s.begin(1800));self.assertEqual(s.next_capture,D(3600))
    def test_multiple_expired_batch_identity(self):
        s=scheduler(600);a=s.begin(2050)
        self.assertEqual((s.dropped,a.cycle,a.scheduled),(3,4,D(1800)))
        event=s.events[0];self.assertEqual(event['classification'],'MISSED')
        self.assertEqual((event['first_cycle'],event['last_cycle']),(1,3))
        self.assertEqual((event['first_target_s'],event['last_target_s'],event['interval_s']),(D(0),D(1200),D(600)))
        self.assertEqual(s.normal.origin,D(0))
    def test_huge_jump_bounded_no_capture_burst(self):
        s=scheduler('.1');self.assertIsNone(s.begin('1000000.06'))
        self.assertEqual(len(s.events),1);self.assertEqual(s.next_capture,D('1000000.1'))
    def test_completion_does_not_relabel_valid_image(self):
        s=scheduler(600);a=s.begin(240);s.finish(900);s.finalize_wait(900)
        self.assertEqual(s.saved,1);self.assertEqual(a.scheduled,D(0))
        self.assertEqual(s.dropped,1);self.assertEqual(s.next_capture,D(1200))
    def test_strict_save_latency_is_not_capture_lateness(self):
        s=scheduler(1,mode='strict');s.begin(0);s.finish('1.01');s.finalize_wait('1.01')
        self.assertEqual(s.dropped,0);a=s.begin('1.01');self.assertEqual(a.scheduled,D(1))
    def test_recovering_has_no_three_late_limit(self):
        s=scheduler(600);origin=s.normal.origin
        for n,lag in enumerate((240,220,200,180,160,140,120,100)):
            a=s.begin(n*600+lag);self.assertEqual(a.scheduled,D(n*600))
            s.finish(a.start+1);s.finalize_wait(a.start+1)
        self.assertEqual(s.saved,8);self.assertEqual(s.dropped,0);self.assertEqual(s.normal.origin,origin)
    def test_recovery_does_not_discard_still_valid_target(self):
        s=scheduler(600);s.begin(0);s.finish(1,saved=False,failure_id=1);s.camera_recovered(660)
        self.assertEqual(s.next_capture,D(600));self.assertEqual(s.dropped,0)
        a=s.begin(660);self.assertEqual(a.scheduled,D(600))
    def test_new_explicit_interval_gets_own_immutable_origin(self):
        s=scheduler(600);s.queue(10,'interval',value=300);a=s.begin(40)
        self.assertEqual((s.normal.origin,a.scheduled),(D(10),D(10)))
        s.finish(41);self.assertEqual(s.next_capture,D(310))
    def test_impossible_budget_is_explicit(self):
        with self.assertRaisesRegex(ValueError,'no valid'):CaptureWindow('.1','.001').offset('.1')
    def test_budget_excludes_save_and_preserves_units(self):
        cs={'exposure':{'auto':False,'exposure_ms':20},'stream':{'fps':100}}
        self.assertEqual(estimate_capture_budget(cs),D('.03'))
        cs['exposure']['auto']=True;self.assertEqual(estimate_capture_budget(cs),D('.01'))
    def test_duration_overrun_accounts_unsaved_planned_targets(self):
        s=Scheduler(1,duration=5);s.capture_window=CaptureWindow(0)
        a=s.begin(0);s.finish(10)
        self.assertEqual(s.saved,1);self.assertEqual(s.dropped,4);self.assertEqual(s.stopped,'duration')
        e=s.events[0];self.assertEqual(e['reason'],'duration_elapsed_unfulfilled')
        self.assertEqual((e['first_cycle'],e['last_cycle']),(2,5))
        self.assertEqual((e['first_target_s'],e['last_target_s']),(D(1),D(4)))
        self.assertEqual(a.scheduled,D(0));self.assertEqual(s.normal.origin,D(0))
    def test_duration_does_not_invent_targets_after_satisfied_image_goal(self):
        s=Scheduler(1,duration=5,max_frames=1);s.capture_window=CaptureWindow(0)
        s.begin(0);s.finish(10)
        self.assertEqual(s.saved,1);self.assertEqual(s.dropped,0)
    def test_invalid_policy_values(self):
        for value in (True,-1,'NaN','Infinity'):
            with self.subTest(value=value),self.assertRaises(ValueError):CaptureWindow(value)


class TrendTests(unittest.TestCase):
    def test_precision_jitter_never_stalled(self):
        t=LagDiagnostics()
        for lag in ('.00008','.00011','.00009','.0001'):
            self.assertEqual(t.observe(lag,1),'ON_TIME');self.assertEqual(len(t.values),0)
    def test_recovering_series(self):
        t=LagDiagnostics();states=[t.observe(x,1) for x in (240,220,200,180,160)]
        self.assertEqual(states[-2:],['RECOVERING','RECOVERING'])
    def test_stalled_material_offset(self):
        t=LagDiagnostics();states=[t.observe(x,1) for x in ('42.1','42.0','42.2','41.9')]
        self.assertEqual(states[-1],'STALLED')
    def test_diverging_and_bounded_history(self):
        t=LagDiagnostics()
        for x in range(1,30):state=t.observe(x,1)
        self.assertEqual(state,'DIVERGING');self.assertEqual(len(t.values),4)
    def test_grid_change_resets_trend(self):
        t=LagDiagnostics()
        for x in (42,42,42,42):t.observe(x,1)
        self.assertEqual(t.observe(42,2),'DELAYED')


class RuntimeTimingTests(unittest.TestCase):
    def execute(self,interval,initial_lag,*,slow_write=0,slow_acquisition=0,jump_to=None,max_frames=1):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);root=Path(tmp.name)
        r=rt.resolve(cwd=root,overrides={'camera':{'selector':{'device':'test'},'settings':{'resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},'exposure':{'auto':False,'exposure_ms':20},'white_balance':{'auto':True}}},'capture':{'interval_s':interval,'max_frames':max_frames},'output':{'format':'png'}})
        vt=rt.VirtualTime();clock=SessionClock(counter=vt.now);vt.t+=initial_lag
        if jump_to is not None:
            def wait(delay):vt.t=max(vt.t+delay,clock.origin+jump_to)
            vt.wait=wait
        camera=rt.FakeCamera(vt);get=camera.get
        def acquiring(**kw):result=get(**kw);vt.t+=slow_acquisition;return result
        camera.get=acquiring
        store=rt.SessionStorage(r,{},dict(controls={},source='fake'));self.addCleanup(store.close)
        save=store.save_image
        def saving(*a):result=save(*a);vt.t+=slow_write;return result
        store.save_image=saving
        m=rt.capture_loop(r.settings,camera,store,clock,vt)
        with Path(store.images.full_path).open() as f:rows=list(csv.DictReader(f))
        with Path(store.logs['timing'].full_path).open() as f:diagnostics=[json.loads(row['diagnostic']) for row in csv.DictReader(f)]
        return m,store,rows,diagnostics,camera
    def test_hour_late_data_published_with_warning_and_diagnostics(self):
        m,s,rows,d,cam=self.execute(3600,60)
        self.assertEqual(m.saved,1);self.assertEqual(m.timing_warnings,1)
        self.assertEqual(s.document['session']['state'],'completed_with_warnings')
        self.assertEqual(rows[0]['timing_classification'],'DELAYED');self.assertEqual(float(rows[0]['lateness_s']),60)
        self.assertEqual(d[0]['timestamp_basis'],'application_acquisition_dispatch')
        self.assertEqual(d[0]['target_s'],'0');self.assertEqual(float(d[0]['capture_start_s']),60)
        for key in ('scheduler_wake_s','scheduler_dispatch_s','capture_budget_basis','acquisition_duration_s','encode_duration_s','write_duration_s','previous_cycle_completion_s','exposure_ms','capture_budget_s'):self.assertIn(key,d[0])
        self.assertEqual(len(list(s.directory.glob('*.png'))),1)
    def test_runtime_jitter_is_clean(self):
        m,s,rows,d,_=self.execute(600,.0001)
        self.assertEqual(m.timing_warnings,0);self.assertEqual(rows[0]['timing_classification'],'ON_TIME')
        self.assertEqual(s.document['session']['state'],'completed')
    def test_six_minute_delay_waits_ten_minute_grid(self):
        m,s,rows,d,cam=self.execute(600,360,jump_to=600)
        self.assertEqual(m.dropped,1);self.assertEqual(rows[0]['cycle'],'2')
        self.assertEqual(float(rows[0]['scheduled_s']),600);self.assertEqual(float(rows[0]['capture_start_s']),600)
        self.assertEqual(cam.seq,1);self.assertEqual(s.document['session']['state'],'completed_with_warnings')
        self.assertIn('first_target_s',Path(s.logs['events'].full_path).read_text())
    def test_slow_save_not_delayed_capture(self):
        m,s,rows,d,_=self.execute(1,0,slow_write=.8)
        self.assertEqual(rows[0]['timing_classification'],'ON_TIME');self.assertEqual(m.saved,1)
        self.assertEqual(m.timing_warnings,0);self.assertGreater(float(rows[0]['latency_s']),.8)
    def test_valid_dispatch_kept_despite_slow_acquisition(self):
        m,s,rows,d,_=self.execute(1,.1,slow_acquisition=.7)
        self.assertEqual(m.saved,1);self.assertEqual(rows[0]['timing_classification'],'DELAYED')
        self.assertAlmostEqual(float(rows[0]['capture_start_s']),.1);self.assertGreater(d[0]['acquisition_duration_s'],.7)

    def test_slow_save_expires_next_slot_without_relabeling_first(self):
        m,s,rows,d,_=self.execute(.5,0,slow_write=.8,max_frames=2)
        self.assertEqual(m.saved,2);self.assertEqual(m.dropped,1)
        self.assertEqual([r['cycle'] for r in rows],['1','3'])
        self.assertEqual(rows[0]['timing_classification'],'ON_TIME')
