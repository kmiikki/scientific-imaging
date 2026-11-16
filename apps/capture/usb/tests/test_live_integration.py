"""Live commands through the actual capture loop, encoder and log writers."""
import csv
from copy import deepcopy
import io
import json
from pathlib import Path
import unittest
from capture_common.clock import SessionClock
from tlcam.events import parse_command
from tlcam.runtime import capture_loop
from tlcam.terminal import Terminal
from camera_shared.backends.usb.controls import candidate_settings
from tlcam.config import resolve
import test_runtime as rt
from test_runtime import VirtualTime, FakeCamera, HAS_IMAGES

if HAS_IMAGES:
    import numpy as np
    from PIL import Image

class ScriptedTerminal(Terminal):
    def __init__(self,vt,events):
        super().__init__(False,stream=io.StringIO());self.vt=vt;self.events=list(events)
    def drain(self):
        while self.events and self.events[0][0]<=self.vt.t-100+1e-9:
            _,text=self.events.pop(0)
            yield parse_command(text)

class ChangingCamera(FakeCamera):
    def __init__(self,vt,settings,frames=None):
        super().__init__(vt,frames);self.settings=deepcopy(settings);self.changes=[]
    def change(self,action,value,*,deadline):
        self.changes.append((self.seq,self.vt.t-100,action,value))
        self.vt.t+=.01
        self.settings=candidate_settings(self.settings,action,value,{})
        return dict(result='OK',settings=deepcopy(self.settings),values={'exposure_ms':self.settings['exposure']['exposure_ms']},source='test',at=self.vt.t)

@unittest.skipUnless(HAS_IMAGES,'Capture dependencies required')
class LiveIntegrationTests(unittest.TestCase):
    setUp=rt.IntegrationTests.setUp
    tearDown=rt.IntegrationTests.tearDown
    storage=rt.IntegrationTests.storage
    def execute(self,events,frames=None):
        vt=VirtualTime();cam=ChangingCamera(vt,self.r.settings['camera']['settings'],frames)
        terminal=ScriptedTerminal(vt,events)
        store=self.storage();clock=SessionClock(counter=vt.now)
        try:
            m=capture_loop(self.r.settings,cam,store,clock,vt,terminal=terminal)
            rows=list(csv.DictReader(io.StringIO(Path(store.images.full_path).read_text())))
            meta=json.loads(store.meta_path.read_text())
            return m,rows,meta,store,cam,terminal
        finally:store.close()
    def test_ns_settings_history_precedes_images_and_initial_settings_immutable(self):
        initial=deepcopy(self.r.settings['camera']['settings'])
        m,rows,meta,store,cam,ui=self.execute([(0,'exp 10 ns')])
        self.assertEqual(m.saved,4)
        self.assertEqual([r['settings_id'] for r in rows],['2']*4)
        self.assertEqual(meta['settings']['camera']['settings'],initial)
        self.assertEqual(meta['history']['settings'][1]['settings']['exposure']['exposure_ms'],10)
        self.assertAlmostEqual(float(rows[0]['time']),.03) # control + fresh-frame health check
        self.assertEqual(cam.changes[0][0],0)
        final=json.loads(store.final_path.read_text())
        self.assertEqual(final['settings']['camera']['settings']['exposure']['exposure_ms'],10)
        self.assertIsNone(final['settings']['schedule'])
        replay=resolve(cwd=self.root,tlconfig=store.final_path)
        self.assertEqual(replay.settings['camera']['settings']['exposure']['exposure_ms'],10)

    def test_final_is_absent_without_surviving_user_setting_change(self):
        for events in ([],[(0,'exp 20 ns')],[(0,'exp 10 ns'),(.3,'exp 20 ns')],
                       [(0,'status'),(.1,'pause'),(.2,'resume')]):
            with self.subTest(events=events):
                self.r.settings['camera']['settings']['exposure'].update(auto=False,exposure_ms=20)
                _,_,meta,store,_,_=self.execute(events)
                self.assertIsNone(store.final_path)
                self.assertNotIn('final_settings',meta['session']['files'])

    def test_only_changes_in_last_schedule_row_create_final(self):
        self.r.settings['schedule']={'events':[{'time_s':0,'action':'interval','value':.5},
                                             {'time_s':.6,'action':'interval','value':.4}]}
        for events,expected in ([([(.1,'exp 10 ns')],False),
                                 ([(.1,'exp 10 ns'),(.8,'exp 15 ns')],True),
                                 ([(.1,'exp 10 ns'),(.8,'exp 15 ns'),(1.0,'exp 10 ns')],False)]):
            with self.subTest(events=events):
                self.r.settings['camera']['settings']['exposure'].update(auto=False,exposure_ms=20)
                _,_,meta,store,_,_=self.execute(events)
                self.assertEqual(store.final_path is not None,expected)
                if expected:
                    final=json.loads(store.final_path.read_text())
                    self.assertEqual(final['session']['program_row'],2)
                    self.assertIsNone(final['settings']['schedule'])
                    self.assertEqual(final['settings']['capture']['interval_s'],.4)
                    self.assertEqual(meta['settings']['schedule'],self.r.settings['schedule'])

    def test_final_preserves_auto_modes_and_ignores_inactive_manual_values(self):
        _,_,_,store,_,_=self.execute([(0,'exp auto ns'),(.1,'awb ns')])
        final=json.loads(store.final_path.read_text())
        self.assertTrue(final['settings']['camera']['settings']['exposure']['auto'])
        self.assertNotIn('exposure_ms',final['settings']['camera']['settings']['exposure'])
        self.assertTrue(final['settings']['camera']['settings']['white_balance']['auto'])
        # Switching to manual and back to the starting auto mode is no change.
        self.r.settings['camera']['settings']['exposure'].update(auto=True,exposure_ms=20)
        _,_,_,store,_,_=self.execute([(0,'exp 10 ns'),(.3,'exp auto ns')])
        self.assertIsNone(store.final_path)

    def test_final_interval_and_digits_replay_from_new_session(self):
        _,_,_,store,_,_=self.execute([(0,'interval .7'),(.1,'digits 5')])
        final=resolve(cwd=self.root,tlconfig=store.final_path)
        self.assertEqual(final.settings['capture']['interval_s'],.7)
        self.assertEqual(final.settings['output']['digits'],5)
        self.assertEqual(final.settings['output']['first_number'],1)

    def test_final_does_not_reactivate_normal_capture_after_motion_return_none(self):
        self.r.settings['capture'].update(duration_s=1,max_frames=None)
        self.r.settings['schedule']={'events':[
            {'time_s':0,'action':'interval','value':.5},
            {'time_s':.1,'action':'motion','value':.2,'hold_s':0,'return':'none','end_s':.5}]}
        _,_,_,store,_,_=self.execute([(.7,'exp 10 ns')])
        final=resolve(cwd=self.root,tlconfig=store.final_path)
        self.assertIsNone(final.settings['capture']['interval_s'])
        self.assertFalse(final.settings['detection']['enabled'])

    def test_rejected_camera_change_does_not_create_final(self):
        from unittest.mock import patch
        reply=dict(result='REJECTED',error='Unsupported control')
        with patch.object(ChangingCamera,'change',return_value=reply):
            _,_,_,store,_,_=self.execute([(0,'exp 10 ns')])
        self.assertIsNone(store.final_path)
    def test_settle_finishes_before_next_queued_camera_control(self):
        m,rows,meta,store,cam,ui=self.execute([(0,'exp 10 s'),(.02,'exp 15 ns')])
        self.assertGreaterEqual(cam.changes[1][0],4)
        self.assertEqual(rows[0]['settings_id'],'3')
        self.assertGreaterEqual(float(rows[0]['time']),.49)
        self.assertEqual(m.dropped,0)
    def test_pause_is_kept_after_settle_and_manual_capture_is_allowed(self):
        self.r.settings['capture'].update(duration_s=1,max_frames=None)
        m,rows,meta,store,cam,ui=self.execute([(0,'pause'),(0,'exp 10 s'),(.2,'capture')])
        self.assertEqual(m.saved,1);self.assertEqual(m.dropped,0)
        self.assertGreaterEqual(float(rows[0]['time']),.2)
        self.assertEqual(m.pauses,{'manual'})
    def test_motion_pair_at_analysis_resolution_and_no_per_image_json(self):
        self.r.settings['capture'].update(interval_s=None,duration_s=1,max_frames=None)
        d=self.r.settings['detection'];d.update(interval_s=.1)
        d['motion_capture'].update(hold_s=.5)
        frames=lambda n:np.full((12,16,3),0 if n==1 else 100,np.uint8)
        m,rows,meta,store,cam,ui=self.execute([(0,'motion .2')],frames)
        self.assertGreater(m.saved,0);self.assertEqual(store.pair_count,1)
        self.assertEqual(rows[0]['trigger'],'motion')
        pairs=list((store.directory/(store.stem+'-motion')).glob('*.png'))
        self.assertEqual(len(pairs),2)
        for p in pairs:
            with Image.open(p) as im:self.assertEqual(im.size,(16,12))
        self.assertEqual(len(list(store.directory.glob('*.json'))),3) # metadata, first image, final settings
        self.assertEqual(meta['session']['counters']['motion_pairs'],1)
    def test_motion_during_pause_does_not_save_pair_or_catch_up(self):
        self.r.settings['capture'].update(interval_s=None,duration_s=1,max_frames=None)
        self.r.settings['detection']['interval_s']=.1
        frames=lambda n:np.full((12,16,3),0 if n==1 else 100,np.uint8)
        m,rows,meta,store,cam,ui=self.execute([(0,'pause'),(0,'motion .2 hold=.7'),(.4,'resume')],frames)
        self.assertGreater(m.saved,0);self.assertEqual(store.pair_count,0)
        self.assertGreaterEqual(float(rows[0]['time']),.4)
        self.assertEqual(m.dropped,0)
    def test_digits_collision_rejected_and_extension_changes_only_future_names(self):
        self.r.settings['output'].update(digits=1,first_number=7)
        self.r.settings['capture']['max_frames']=4
        m,rows,meta,store,cam,ui=self.execute([(.1,'digits 2')])
        self.assertEqual([r['filename'] for r in rows],['sample-7.png','sample-08.png','sample-09.png','sample-10.png'])
        self.assertEqual(meta['settings']['output']['digits'],1)
        self.assertEqual(meta['history']['runtime'][0]['value'],2)
        # A future conflicting number, in any padding, must reject the range.
        store=self.storage()
        try:
            (store.directory/'sample-00056.png').write_bytes(b'old')
            with self.assertRaises(ValueError):store.change_digits(2,8,.1)
            self.assertEqual(store.o['digits'],1)
            self.assertEqual((store.directory/'sample-00056.png').read_bytes(),b'old')
        finally:store.close()

if __name__=='__main__':unittest.main()
