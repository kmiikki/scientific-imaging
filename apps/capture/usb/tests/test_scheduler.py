import io
import unittest
from decimal import Decimal
from tlcam.scheduler import Scheduler, FailureCounter
from capture_common.values import seconds as D


class TimingTests(unittest.TestCase):
    def cycle(self, s, start, end, **kwargs):
        a = s.begin(start)
        self.assertIsNotNone(a)
        s.finish(end, **kwargs)
        s.finalize_wait(end)
        return a

    def test_fractional_grid_does_not_drift(self):
        s = Scheduler(.1)
        for i in range(1000):
            t = D(i)/10
            a = self.cycle(s, t, t+D('.03'))
            self.assertEqual(a.scheduled, t)
        self.assertEqual(s.next_capture, D(100))

    def test_adaptive_catches_up(self):
        s = Scheduler(1)
        self.cycle(s, 0, 1.1)
        self.cycle(s, 1.1, 1.8)
        self.assertEqual(s.dropped, 0)
        self.assertEqual(s.next_capture, D(2))
        self.assertEqual(s.late, 0)

    def test_adaptive_three_late_cycles(self):
        s = Scheduler(1)
        for start,end in [(0,1.4),(1.4,2.8),(2.8,4.2)]:
            self.cycle(s,start,end)
        self.assertEqual((s.saved,s.dropped,s.cycle), (3,2,5))
        self.assertEqual(s.next_capture,D(5))

    def test_third_cycle_reaches_grid(self):
        s = Scheduler(1)
        self.cycle(s,0,1.2); self.cycle(s,1.2,2.2); self.cycle(s,2.2,3)
        self.assertEqual(s.dropped,0)
        self.assertEqual(s.next_capture,D(3))

    def test_strict_keeps_saved_image(self):
        s = Scheduler(1,mode='strict')
        self.cycle(s,0,1.01)
        self.assertEqual((s.saved,s.number,s.cycle,s.dropped),(1,2,2,1))
        self.assertEqual(s.next_capture,D(2))

    def test_last_wait_recalculated_after_drop_logging(self):
        s = Scheduler(1,mode='strict')
        self.cycle(s,0,1.01)
        wait=s.finalize_wait(2.01) # the event log was very slow
        self.assertEqual(s.next_capture,D(3))
        self.assertEqual(wait,D('.99'))
        self.assertEqual(s.dropped,2)

    def test_repeated_wait_does_not_increment_adaptive_count(self):
        s=Scheduler(1)
        self.cycle(s,0,1.01)
        s.finalize_wait(1.02);s.finalize_wait(1.03)
        self.assertEqual(s.late,1)

    def test_duration_finishes_cycle_but_no_new_one(self):
        s=Scheduler(2,duration=1)
        self.cycle(s,0,1.3)
        self.assertEqual(s.saved,1)
        self.assertIsNone(s.begin(2))
        self.assertEqual(s.stopped,'duration')

    def test_number_limit(self):
        s=Scheduler(1,first_number=9,digits=1)
        self.cycle(s,0,.1)
        self.assertEqual(s.stopped,'number_limit')
        self.assertIsNone(s.begin(1))

    def test_failures_do_not_consume_image_numbers(self):
        s=Scheduler(2)
        self.cycle(s,0,.1,saved=False,failure_id=1)
        a=self.cycle(s,2,2.1)
        self.assertEqual(a.number,1)
        self.assertEqual((s.cycle,s.number),(2,2))

    def test_camera_outage_spec_example(self):
        s=Scheduler(2)
        self.cycle(s,0,.1)
        self.cycle(s,2,2.1,saved=False,failure_id=1)
        s.camera_recovered(6)
        a=self.cycle(s,6,6.1)
        self.assertEqual((a.cycle,a.number),(4,2))
        self.assertEqual(s.events[-2]['reason'],'camera_unavailable')

    def test_interval_changes_grid_immediately(self):
        s=Scheduler(10)
        self.cycle(s,0,.1)
        s.queue(3,'interval',value=4);s.advance(3)
        self.assertEqual(s.current,D(4))
        self.assertEqual(s.next_capture,D(3))
        self.cycle(s,3,3.1)
        self.assertEqual(s.next_capture,D(7))

    def test_interval_does_not_resynchronize(self):
        s=Scheduler(10)
        self.cycle(s,0,.1)
        s.queue(2.2,'interval',value=1.5);s.advance(2.2)
        self.assertEqual(s.next_capture,D('2.2'))
        self.cycle(s,2.2,2.3)
        self.assertEqual(s.next_capture,D('3.7'))

    def test_decimal_schedule_start_is_not_rounded(self):
        s=Scheduler(None)
        s.add_schedule([{'time_s':10.5,'action':'interval','value':2}])
        self.cycle(s,10.5,10.6)
        self.assertEqual(s.next_capture,D('12.5'))

    def test_capture_commands_are_independent_and_preserve_grid(self):
        s=Scheduler(10)
        self.cycle(s,0,.1)
        s.queue(2.2,'capture');s.queue(2.3,'capture');s.advance(2.3)
        self.assertEqual(s.next_capture,D('2.2'))
        for t in (2.3,2.5):
            self.assertEqual(self.cycle(s,t,t+.1).trigger,'capture')
        self.assertEqual(s.next_capture,D(10))
        self.assertEqual(s.saved,3)

    def test_failed_capture_does_not_reset_grid(self):
        s=Scheduler(10)
        self.cycle(s,0,.1)
        s.queue(2,'capture');s.advance(2)
        self.cycle(s,3,3.1,saved=False,failure_id=1)
        self.assertEqual(s.next_capture,D(10))

    def test_pause_sources_are_independent(self):
        s=Scheduler(2)
        s.queue(0,'pause');s.queue(0,'schedule_stop');s.advance(0)
        s.queue(3,'resume');s.advance(3)
        self.assertIsNone(s.next_capture)
        s.queue(5,'schedule_resume');s.advance(5)
        self.assertEqual(s.next_capture,D(6))
        self.assertEqual(s.cycle,0)

    def test_capture_while_paused_keeps_pause(self):
        s=Scheduler(2)
        s.queue(0,'pause');s.queue(0,'capture');s.advance(0)
        self.cycle(s,1,1.1)
        self.assertIn('manual',s.pauses)
        self.assertIsNone(s.next_capture)

    def test_settle_does_not_create_debt(self):
        s=Scheduler(1)
        self.cycle(s,0,.1)
        s.queue(.2,'settle_start');s.queue(8,'settle_end')
        s.advance(8)
        self.cycle(s,8,8.1)
        self.assertEqual((s.cycle,s.dropped),(2,0))

    def test_schedule_then_terminal_at_same_time(self):
        s=Scheduler(None)
        s.queue(1,'interval',value=3)
        s.add_schedule([{'time_s':1,'action':'interval','value':10}])
        s.advance(1)
        self.assertEqual(s.current,D(3))
        self.cycle(s,1,1.1)
        self.assertEqual(s.next_capture,D(4))

    def test_long_cycle_does_not_capture_intermediate_schedule_states(self):
        s=Scheduler(1)
        s.queue(1,'schedule_interval',value=4);s.queue(2,'schedule_stop')
        s.begin(0);s.finish(3);s.finalize_wait(3)
        self.assertEqual(s.saved,1)
        self.assertIsNone(s.next_capture)

    def test_quit_during_cycle_preserves_saved_image(self):
        s=Scheduler(1)
        s.queue(.2,'quit')
        self.cycle(s,0,.5)
        self.assertEqual((s.saved,s.stopped),(1,'requested'))

    def test_simultaneous_limit_blocks_capture(self):
        s=Scheduler(2,duration=1)
        s.queue(0,'capture')
        self.assertIsNone(s.begin(1))

    def motion(self,return_mode='previous'):
        s=Scheduler(10)
        s.queue(20,'motion_start',interval=2,hold=0,return_mode=return_mode)
        s.queue(60,'motion_end')
        return s

    def test_capture_during_motion_does_not_replace_return_grid(self):
        s=Scheduler(10)
        self.cycle(s,0,.1)
        s.queue(1,'motion_start',interval=2,hold=4,return_mode='previous')
        s.queue(2,'detection',result='detected')
        self.cycle(s,2,2.1)
        s.queue(3,'capture')
        self.cycle(s,3,3.1)
        self.assertEqual(s.next_capture,D(4))
        s.advance(6)
        self.assertEqual(s.next_capture,D(10))
        self.assertEqual(s.dropped,0)

    def test_motion_return_none_retains_current(self):
        s=self.motion('none');s.advance(60)
        self.assertEqual(s.current,D(10))
        self.assertIsNone(s.next_capture)

    def test_no_motion_image_keeps_normal_grid(self):
        s=Scheduler(10)
        self.cycle(s,0,.1)
        s.queue(2,'motion_start',interval=2,return_mode='previous')
        s.queue(4,'motion_end');s.advance(4)
        self.assertEqual(s.next_capture,D(10))
        self.assertEqual(s.saved,1)

    def test_current_changes_without_any_motion_image(self):
        s=Scheduler(10)
        s.queue(0,'pause')
        s.queue(1,'motion_start',interval=2,hold=5,return_mode='previous')
        s.queue(2,'detection',result='detected')
        s.advance(2)
        s.queue(3,'interval',value=7);s.advance(3)
        self.assertEqual(s.current,D(7))
        self.assertEqual(s.motion_grid.interval,D(2))
        self.assertIsNone(s.next_capture)
        s.advance(7)
        s.queue(8,'resume');s.advance(8)
        self.assertEqual(s.next_capture,D(10))
        self.assertEqual(s.saved,0)

    def test_positive_hold_not_evaluated_does_not_extend(self):
        s=Scheduler(None)
        s.queue(0,'motion_start',interval=1,hold=5,return_mode='none')
        s.queue(1,'detection',result='detected');s.advance(1)
        self.cycle(s,1,1.1)
        s.queue(5,'detection',result='not_evaluated');s.advance(5)
        self.assertTrue(s.burst)
        s.advance(6)
        self.assertFalse(s.burst)
        self.assertIsNone(s.next_capture)

    def test_zero_hold_requires_evaluated_no_change(self):
        s=Scheduler(None)
        s.queue(0,'motion_start',interval=1,hold=0,return_mode='none')
        s.queue(1,'detection',result='detected');s.advance(1)
        self.cycle(s,1,1.1)
        s.queue(2,'detection',result='not_evaluated');s.advance(2)
        self.assertTrue(s.burst)
        s.queue(3,'detection',result='no_change');s.advance(3)
        self.assertFalse(s.burst)

    def test_wall_clock_does_not_exist_in_scheduler(self):
        s=Scheduler(2)
        self.cycle(s,0,.1)
        self.assertEqual(s.next_capture,D(2))
        with self.assertRaises(ValueError):s.advance(0)

    def test_simultaneous_interval_and_detection_use_one_image(self):
        s=Scheduler(10)
        s.queue(0,'base_motion',interval=2,return_mode='previous')
        self.cycle(s,0,.1)
        s.queue(10,'detection',result='detected')
        a=self.cycle(s,10,10.1)
        self.assertEqual(a.trigger,'motion')
        self.assertEqual(s.saved,2)
        self.assertEqual(s.next_capture,D(12))

    def test_replaced_motion_is_never_restored(self):
        s=Scheduler(None)
        s.queue(0,'base_motion',interval=5,return_mode='none')
        s.queue(10,'motion_start',interval=1,return_mode='none')
        s.queue(20,'motion_end');s.advance(20)
        s.queue(21,'detection',result='detected');s.advance(21)
        self.assertIsNone(s.begin(21))
        self.assertIsNone(s.motion)

    def test_same_failure_is_counted_once(self):
        f=FailureCounter()
        self.assertFalse(f.failed(1));self.assertFalse(f.failed(1));self.assertFalse(f.failed(1))
        self.assertEqual(f.count,1)
        self.assertFalse(f.failed(2));self.assertTrue(f.failed(3))

    def test_fresh_frame_resets_failures_but_old_report_does_not_recur(self):
        f=FailureCounter();f.failed(1);f.fresh_frame();f.failed(1)
        self.assertEqual(f.count,0)
        f.failed(2);self.assertEqual(f.count,1)


if __name__=='__main__':unittest.main()
