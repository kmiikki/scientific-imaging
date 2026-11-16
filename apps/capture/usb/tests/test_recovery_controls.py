"""Runtime controls and recovery with real session logs and scripted hardware."""
from copy import deepcopy
import csv
import io
import json
from pathlib import Path
import unittest
from unittest.mock import patch, Mock
from capture_common.clock import SessionClock
from camera_shared.errors import AcquisitionError, CameraDisconnected, ControlFatal
from camera_shared.backends.usb.backend import USBBackend
from camera_shared.backends.usb.controls import CameraControls
from tlcam.runtime import capture_loop
import test_runtime as rt
from test_runtime import VirtualTime, HAS_IMAGES
from test_live_integration import ChangingCamera, ScriptedTerminal

class IdentityTests(unittest.TestCase):
    def test_reopen_resolves_same_physical_identity_not_old_index(self):
        old={'key':'1234:5678','instance_id':'physical-A','device':'0'}
        current=dict(old,device='2')
        with patch('camera_shared.backends.usb.backend.select_camera',return_value=current) as select,patch('camera_shared.backends.usb.backend.USBCamera') as camera:
            USBBackend().open(old,{'stream':{}},generation=2)
        select.assert_called_once_with({'key':'1234:5678','instance_id':'physical-A'})
        self.assertEqual(camera.call_args.args[0]['device'],'2')
        self.assertEqual(camera.call_args.kwargs['generation'],2)
    def test_disappeared_device_does_not_open_another(self):
        with patch('camera_shared.backends.usb.backend.select_camera',side_effect=ValueError('Camera selection matched 0 devices')),patch('camera_shared.backends.usb.backend.USBCamera') as camera:
            with self.assertRaises(CameraDisconnected):USBBackend().open({'instance_id':'A'},{})
            camera.assert_not_called()

@unittest.skipUnless(HAS_IMAGES,'Image dependencies required')
class RecoveryTests(unittest.TestCase):
    setUp=rt.IntegrationTests.setUp
    tearDown=rt.IntegrationTests.tearDown
    storage=rt.IntegrationTests.storage
    def execute_control(self,failure=None,recovery_fails=0):
        vt=VirtualTime();settings=self.r.settings['camera']['settings']
        class Camera(ChangingCamera):
            after=False
            def change(self,*args,**kwargs):
                if failure=='control_unknown':raise AcquisitionError('control response missing')
                if failure=='rollback_failed':raise ControlFatal('rollback failed')
                if failure=='rejected':return dict(result='REJECTED',settings=deepcopy(self.settings),error='unsupported')
                reply=super().change(*args,**kwargs);self.after=True;return reply
            def get(self,**kwargs):
                if self.after and failure=='stream':raise AcquisitionError('stream stalled')
                return super().get(**kwargs)
        camera=Camera(vt,settings);ui=ScriptedTerminal(vt,[(0,'exp 10 ns')]);store=self.storage()
        clock=SessionClock(counter=vt.now);opened=[]
        def reopen():
            opened.append(deepcopy(self.r.settings['camera']['settings']))
            if len(opened)<=recovery_fails:raise CameraDisconnected('Physical camera disappeared')
            return ChangingCamera(vt,self.r.settings['camera']['settings'])
        # Recover uses the real settle function with a deterministic test clock.
        from camera_shared.settle import settle
        with patch('tlcam.runtime.settle',side_effect=lambda *a,**kw:settle(*a,**kw,counter=vt.now)):
            try:
                m=capture_loop(self.r.settings,camera,store,clock,vt,terminal=ui,reopen=reopen)
                self.last_metadata=json.loads(store.meta_path.read_text())
                self.last_final=store.final_path
                events=list(csv.DictReader(Path(store.logs['events'].full_path).open()))
                return m,events,opened,ui.stream.getvalue()
            finally:store.close()
    def test_successful_control_health_failure_recovers_same_session(self):
        m,events,opened,text=self.execute_control('stream')
        self.assertEqual(m.saved,4);self.assertEqual(m.failures.count,0)
        self.assertEqual(len(opened),1);self.assertEqual(opened[0]['exposure']['exposure_ms'],10)
        self.assertTrue(any(e['event']=='stream_health' and e['result']=='ERROR' for e in events))
        self.assertIn('Camera recovered; capture continues',text)
    def test_unknown_control_recovers_previous_settings_without_counting_as_frame_failure(self):
        for kind in ('control_unknown','rollback_failed'):
            with self.subTest(kind=kind):
                m,events,opened,text=self.execute_control(kind)
                self.assertEqual(m.saved,4);self.assertEqual(m.failures.count,0)
                self.assertEqual(opened[0]['exposure']['exposure_ms'],20)
                self.assertTrue(any(e['event']=='control_error' for e in events))
                self.assertFalse(any(e['event']=='camera_error' for e in events))
    def test_rejected_control_does_not_reopen_or_stop_capture(self):
        m,events,opened,text=self.execute_control('rejected')
        self.assertEqual(m.saved,4);self.assertEqual(opened,[])
        self.assertIn('unsupported',text)
    def test_stream_failure_then_two_failed_reopens_reaches_limit_exactly(self):
        m,events,opened,text=self.execute_control('stream',recovery_fails=2)
        self.assertEqual(m.stopped,'camera_failures');self.assertEqual(m.failures.count,3)
        self.assertEqual(len(opened),2)
        self.assertIn('Camera failure (3/3)',text)
        self.assertTrue(any(e['event']=='camera_disappeared' for e in events))
    def test_second_reopen_success_resets_previous_failure_streak(self):
        m,events,opened,text=self.execute_control('stream',recovery_fails=1)
        self.assertEqual(m.saved,4);self.assertEqual(m.failures.count,0)
        self.assertEqual(len(opened),2)
        self.assertIn('Camera failure (2/3)',text)
        self.assertIn('Camera recovered',text)
    def test_unknown_control_allows_three_recovery_failures(self):
        m,events,opened,text=self.execute_control('control_unknown',recovery_fails=3)
        self.assertEqual(m.failures.count,3);self.assertEqual(len(opened),3)
        self.assertFalse(self.last_metadata['session']['control_state_verified'])
        self.assertIsNone(self.last_final)
    def test_ct_does_not_reapply_directshow_exposure(self):
        c=object.__new__(CameraControls);c.linux=False;c.cap=object();c.camera={};c.caps={}
        c.win=Mock();c.prepare=Mock();c.readback=Mock(return_value={})
        c.apply({'exposure':{'auto':True},'white_balance':{'auto':False,'ct_k':2700}},changed='ct')
        c.win.set_auto_exposure.assert_not_called();c.win.set_exposure_ms.assert_not_called()
        c.win.set_white_balance_temperature.assert_called_once_with(c.cap,2700)
