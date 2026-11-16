"""Latest approved runtime semantics; no hardware or wall-clock scheduling."""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal as D
import io
import importlib.util
import queue
import unittest
from unittest.mock import patch
from tlcam.config import DEFAULTS
from tlcam.events import parse_command, resolve_end
from tlcam.scheduler import Scheduler
from tlcam.terminal import Terminal
from camera_shared.backends.usb.controls import CameraControls, ControlFatal, ControlRejected


class CommandTests(unittest.TestCase):
    def test_aliases_and_settle(self):
        self.assertEqual(parse_command('exp 12.5 ns').data,{'value':12.5,'settle':False})
        self.assertEqual(parse_command('awb s').action,'ct')
        self.assertEqual(parse_command('awb ns').data,{'value':'auto','settle':False})
        self.assertEqual(parse_command('?').action,'help')
        self.assertIsNone(parse_command('   '))
    def test_no_obsolete_aliases_or_nonfinite_values(self):
        for cmd in ('start','stop','end','interval 2 now','interval nan','interval 0','exposure inf','bgain auto','digits 7','motion 2 hold=3 hold=4'):
            with self.subTest(cmd=cmd),self.assertRaises(ValueError):parse_command(cmd)
    def test_decimal_interval_and_motion_options(self):
        self.assertEqual(parse_command('interval .1').data['value'],D('.1'))
        self.assertEqual(parse_command('motion .5 end=+60 hold=4 return=none').data,
                         dict(interval=D('.5'),end='+60',hold=D(4),**{'return':'none'}))
    def test_end_absolute_relative_clock_next_day(self):
        epoch=datetime(2026,9,25,12,0,0).timestamp()
        self.assertEqual(resolve_end('+60',10,epoch),D(70))
        self.assertEqual(resolve_end('20',10,epoch),D(20))
        self.assertEqual(resolve_end('12:00:00',10,epoch),D(86410))
        self.assertEqual(resolve_end('12:00:01',10,epoch),D(11))
        with self.assertRaises(ValueError):resolve_end('9',10,epoch)
        with self.assertRaises(ValueError):resolve_end('24:00:00',10,epoch)


class RuntimeTimingTests(unittest.TestCase):
    def complete(self,s,t):
        a=s.begin(t);self.assertIsNotNone(a);s.finish(D(str(t))+D('.01'));return a
    def test_pause_interval_resume_preserves_origin(self):
        s=Scheduler(10)
        s.queue(105,'pause');s.queue(107,'interval',value=4);s.queue(114,'resume')
        s.advance(114)
        self.assertEqual(s.next_capture,D(115))
        self.assertEqual((s.cycle,s.dropped),(0,0))
    def test_detection_during_pause_resumes_motion_grid(self):
        s=Scheduler(10)
        s.queue(0,'pause');s.queue(0,'motion_start',interval=2,hold=10,return_mode='previous')
        s.queue(3,'detection',result='detected');s.advance(4)
        self.assertTrue(s.burst);self.assertIsNone(s.next_capture)
        s.queue(6,'resume');s.advance(6)
        self.assertEqual(s.next_capture,D(7))
        self.assertEqual((s.cycle,s.dropped),(0,0))
    def test_capture_overrides_only_one_due_slot(self):
        s=Scheduler(2);self.complete(s,0)
        s.queue(2,'capture');a=self.complete(s,2)
        self.assertEqual((a.trigger,a.cycle,s.dropped),('capture',3,1))
        self.assertEqual(s.next_capture,D(4))
        drop=next(e for e in s.events if e['kind']=='drop')
        self.assertEqual((drop['reason'],drop['first_cycle'],drop['last_cycle']),('capture_override',2,2))
    def test_manual_cost_uses_strict_overrun_policy(self):
        s=Scheduler(2,mode='strict');self.complete(s,0)
        s.queue(1,'capture');s.begin(1);s.finish(2.2);s.finalize_wait(2.2)
        self.assertEqual((s.saved,s.dropped,s.next_capture),(2,1,D(4)))
    def test_latest_normal_interval_used_after_hold(self):
        s=Scheduler(10)
        s.queue(0,'motion_start',interval=2,hold=5,return_mode='previous')
        s.queue(1,'detection',result='detected');self.complete(s,1)
        s.queue(2,'interval',value=3);s.advance(2)
        self.assertEqual(s.next_capture,D(3))
        self.assertEqual(s.motion_grid.origin,D(1))
        s.advance(6)
        self.assertEqual(s.next_capture,D(8))
    def test_end_after_manual_capture_uses_return_none(self):
        s=Scheduler(10);self.complete(s,0)
        s.queue(1,'motion_start',interval=2,hold=0,return_mode='none')
        s.queue(2,'detection',result='detected');self.complete(s,2)
        s.queue(3,'capture');self.complete(s,3)
        s.queue(4,'motion_end');s.advance(4)
        self.assertFalse(s.burst);self.assertEqual(s.current,D(10));self.assertIsNone(s.next_capture)
    def test_end_does_not_cancel_positive_hold(self):
        s=Scheduler(None)
        s.queue(0,'motion_start',interval=2,hold=5,return_mode='none')
        s.queue(1,'detection',result='detected');self.complete(s,1)
        s.queue(2,'motion_off');s.advance(2)
        self.assertTrue(s.burst);self.assertIsNone(s.motion)
        self.assertEqual(s.next_capture,D(3))
        s.advance(6);self.assertFalse(s.burst)
    def test_replacement_waits_for_detection_and_old_end_is_scoped(self):
        s=Scheduler(10)
        s.queue(0,'motion_start',rule_id='old',interval=2,hold=8,return_mode='none')
        s.queue(1,'detection',result='detected');self.complete(s,1)
        s.queue(2,'motion_start',rule_id='new',interval=3,hold=4,return_mode='previous')
        s.queue(3,'motion_end',rule_id='old');s.advance(3)
        self.assertEqual(s.active_rule['id'],'old');self.assertEqual(s.motion['id'],'new')
        s.queue(4,'detection',result='detected');s.advance(4)
        self.assertEqual(s.active_rule['id'],'new');self.assertEqual(s.hold_until,D(8))
        self.assertEqual(s.motion_grid.origin,D(4))
        s.advance(8);self.assertEqual(s.next_capture,D(10))
    def test_detection_exact_end_rejected_exact_hold_expiry_refreshes(self):
        s=Scheduler(None)
        s.queue(0,'motion_start',rule_id='r',interval=1,hold=2,return_mode='none',end=5)
        s.queue(1,'detection',result='detected')
        s.queue(3,'detection',result='detected');s.advance(3)
        self.assertEqual(s.hold_until,D(5))
        s.queue(5,'detection',result='detected');s.queue(5,'motion_end',rule_id='r');s.advance(5)
        self.assertFalse(s.burst);self.assertIsNone(s.motion)
    def test_settle_masks_capture_but_not_schedule_hold_or_manual_pause(self):
        s=Scheduler(10)
        s.queue(0,'motion_start',interval=1,hold=2,return_mode='previous')
        s.queue(1,'detection',result='detected');self.complete(s,1)
        s.queue(2,'settle_start');s.queue(2,'pause');s.queue(3,'interval',value=4)
        s.queue(4,'detection',result='detected');s.queue(6,'settle_end');s.advance(6)
        self.assertFalse(s.burst);self.assertEqual(s.current,D(4))
        self.assertEqual(s.pauses,{'manual'});self.assertEqual(s.dropped,0)
        s.queue(6.5,'resume');s.advance(6.5);self.assertEqual(s.next_capture,D(7))
    def test_previous_runtime_validation_and_rejection_preserve_old_rule(self):
        s=Scheduler(None)
        s.add_schedule([dict(time_s=10,action='motion',value=2,**{'return':'previous'})])
        s.queue(5,'interval',value=3);s.advance(10)
        self.assertEqual(s.motion['return_mode'],'previous')
        t=Scheduler(None);t.queue(1,'motion_start',interval=2,return_mode='previous');t.advance(1)
        self.assertIsNone(t.motion)
        self.assertEqual(t.events[-1]['kind'],'event_rejected')
    def test_runtime_settle_default_schedule_change(self):
        s=Scheduler(2)
        s.add_schedule([dict(time_s=1,action='runtime_settle',value=False)])
        s.advance(1);self.assertFalse(s.runtime_settle)


class TerminalTests(unittest.TestCase):
    def setUp(self):self.ui=Terminal(True,stream=io.StringIO(),reader=lambda:'')
    def type(self,s):
        for c in s:self.ui.feed_key(c)
    def test_default_off_tab_edit_and_prompt_cycle(self):
        self.type('capture\r');self.assertEqual(list(self.ui.drain()),[])
        self.type('\tinterval 2\t')
        self.assertEqual(self.ui.text,'interval 2');self.assertTrue(self.ui.command_line)
        self.type('\x1b');self.assertEqual(self.ui.text,'')
        self.ui.update({'Cycle':856});self.assertEqual(self.ui._prompt(),'C0856 E+> ')
        self.type('capture\r\t');self.assertFalse(self.ui.command_line)
        self.assertEqual([e.action for e in self.ui.drain()],['capture'])
    def test_quit_requires_yes_and_escape_cancels(self):
        self.type('\tquit\r');self.assertTrue(self.ui.confirm)
        self.type('\r');self.assertFalse(self.ui.confirm);self.assertEqual(list(self.ui.drain()),[])
        self.type('quit\r\x1b');self.assertFalse(self.ui.confirm)
        self.type('quit\ry\r');self.assertEqual([e.action for e in self.ui.drain()],['quit'])
    def test_overlay_dismiss_key_is_not_a_command(self):
        self.ui.command_line=True;self.ui.overlay='help'
        self.type('x');self.assertIsNone(self.ui.overlay);self.assertEqual(self.ui.text,'')
    def test_queue_and_normal_echo_are_bounded(self):
        for _ in range(1000):self.ui.emit('row')
        self.assertEqual(self.ui.output.qsize(),256);self.assertEqual(self.ui.hidden,744)
        self.ui.emit('important',essential=True)
        self.assertTrue(any(x[1]=='important' for x in list(self.ui.output.queue)))
        self.ui.page('help') # full queue must not terminate capture
    def test_echo_off_preserves_essential_non_tty_output(self):
        out=io.StringIO();ui=Terminal(False,stream=out);ui.set_echo(False)
        ui.emit('hidden');ui.emit('error',essential=True)
        self.assertEqual(out.getvalue(),'error\n')


@unittest.skipUnless(importlib.util.find_spec('cv2'),'OpenCV control helper dependency required')
class ControlsTests(unittest.TestCase):
    def setUp(self):
        self.native={'auto_exposure':{'value':1,'menu':{1:'Manual',3:'Aperture'}},
          'exposure_time_absolute':{'value':200,'min':1,'max':10000,'step':1},
          'gain':{'value':100,'min':0,'max':255,'step':1},
          'autogain':{'value':1,'min':0,'max':1,'step':1},
          'white_balance_automatic':{'value':1,'min':0,'max':1},
          'white_balance_temperature':{'value':5000,'min':2800,'max':6500,'step':50}}
        self.c=CameraControls({},None,True)
        self.c.settings={'exposure':{'auto':False,'exposure_ms':20},'white_balance':{'auto':True}}
        self.writes=[];self.reject=None;self.bad_readback=False
        def write(cam,k,v):
            self.writes.append((k,v))
            if self.reject and self.reject(k,v):return False
            self.native[k]['value']=v
            return True
        self.get=patch('camera_shared.backends.usb.controls.usb.get_controls',side_effect=lambda *_:deepcopy(self.native));self.get.start()
        self.set=patch('camera_shared.backends.usb.controls.usb.set_control',side_effect=write);self.set.start()
        self.addCleanup(self.get.stop);self.addCleanup(self.set.stop)
    def test_success_and_unsupported_rejection_before_writes(self):
        reply=self.c.change('exposure',25)
        self.assertEqual(reply['result'],'OK');self.assertEqual(reply['values']['exposure_ms'],25)
        self.writes.clear()
        with self.assertRaises(ValueError):self.c.change('ct',5025)
        self.assertEqual(self.writes,[])
    def test_partial_write_failure_restores_previous_working_state(self):
        old=deepcopy(self.c.settings)
        self.reject=lambda k,v:k=='exposure_time_absolute' and v==250
        reply=self.c.change('exposure',25)
        self.assertEqual(reply['result'],'ROLLED_BACK');self.assertEqual(self.c.settings,old)
        self.assertEqual(self.native['exposure_time_absolute']['value'],200)
    def test_failed_manual_gain_restores_implicit_auto_gain(self):
        self.reject=lambda k,v:k=='gain' and v==101
        reply=self.c.change('gain',101)
        self.assertEqual(reply['result'],'ROLLED_BACK')
        self.assertEqual(self.native['autogain']['value'],1)
    def test_readback_mismatch_restores_old_settings(self):
        def mismatched(cam,k,v):
            if k=='exposure_time_absolute' and v==250:
                self.native[k]['value']=240
                return True
            self.native[k]['value']=v
            return True
        with patch('camera_shared.backends.usb.controls.usb.set_control',side_effect=mismatched):
            reply=self.c.change('exposure',25)
        self.assertEqual(reply['result'],'ROLLED_BACK')
        self.assertEqual(reply['values']['exposure_ms'],20)

    def test_rollback_failure_is_fatal(self):
        self.reject=lambda k,v:k=='exposure_time_absolute'
        with self.assertRaises(ControlFatal):self.c.change('exposure',25)
    def test_independent_auto_gain_needs_capability(self):
        del self.native['autogain']
        with self.assertRaises(ControlRejected):self.c.change('gain','auto')
        self.assertEqual(self.writes,[])


try:
    import numpy as np
    from camera_shared.detection import Detector
    HAS_IMAGES=True
except ImportError:HAS_IMAGES=False

@unittest.skipUnless(HAS_IMAGES,'Capture dependencies required')
class DetectorTests(unittest.TestCase):
    def settings(self,**kw):
        s=deepcopy(DEFAULTS['detection']);s.update(kw);return s
    def image(self,n,h=12,w=16):return np.full((h,w,3),n,np.uint8)
    def test_slow_change_accumulates_only_in_change_mode(self):
        for mode,expected in [('motion','no_change'),('change','detected')]:
            d=Detector(self.settings(mode=mode,metric='mean'))
            results=[d.analyze(self.image(n),i,i)['result'] for i,n in enumerate([0,4,8,12])]
            self.assertEqual(results[0],'not_evaluated');self.assertEqual(results[-1],expected)
    def test_reference_reset_and_duplicate_frame(self):
        d=Detector(self.settings())
        d.analyze(self.image(0),1,0)
        self.assertEqual(d.analyze(self.image(100),1,1)['result'],'not_evaluated')
        self.assertEqual(d.analyze(self.image(100),2,2)['result'],'detected')
        d.reset();self.assertEqual(d.analyze(self.image(0),3,3)['result'],'not_evaluated')
    def test_small_roi_preserved_large_roi_resized(self):
        d=Detector(self.settings(channel='rgb'))
        self.assertEqual(d.prepare(self.image(0,5,7)).shape,(5,7,3))
        self.assertEqual(d.prepare(self.image(0,1200,1920)).shape,(400,640,3))
    def test_mean_uses_original_pixels_not_median_or_resize(self):
        s=self.settings(metric='mean',channel='r');s['mean']['threshold']=1
        d=Detector(s);a=self.image(0,3,3);b=a.copy();b[1,1,2]=90
        self.assertEqual(d.prepare(b)[1,1],90)
        d.analyze(a,1,0);result=d.analyze(b,2,1)
        self.assertEqual(result['score'],10);self.assertEqual(result['result'],'detected')
    def test_rgb_counts_changed_pixel_once(self):
        s=self.settings(channel='rgb');s['pixels']['denoise']['method']='off'
        d=Detector(s);a=self.image(0,10,10);b=a.copy();b[0,0]=100
        d.analyze(a,1,0);result=d.analyze(b,2,1)
        self.assertEqual(result['score'],1)
    def test_blue_does_not_trigger_red_and_mean_direction(self):
        d=Detector(self.settings(channel='r',metric='mean'))
        a=self.image(100);b=a.copy();b[:,:,0]=0
        d.analyze(a,1,0);self.assertEqual(d.analyze(b,2,1)['result'],'no_change')
        s=self.settings(metric='mean');s['mean']['direction']='decrease';d=Detector(s)
        d.analyze(a,1,0);self.assertEqual(d.analyze(self.image(120),2,1)['result'],'no_change')
        self.assertEqual(d.analyze(self.image(90),3,2)['result'],'detected')

if __name__=='__main__':unittest.main()
