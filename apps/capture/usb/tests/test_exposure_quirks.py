"""Measured cases, activation exclusions and real control/worker/log boundaries."""
from copy import deepcopy
import csv
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from camera_shared.backends.usb.exposure_quirks import (
    snap_lifecam_exposure, select_exposure_mapping, exposure_mapping_notices)
from camera_shared.backends.usb.controls import CameraControls

try:
    import cv2
    import numpy as np
    from PIL import Image
    HAS_IMAGES = True
except ImportError:
    HAS_IMAGES = False

CAMERA = {'key': '045e:0772', 'name': 'Any friendly name',
          'device': '/dev/video-test', 'serial': 'same-physical-camera'}
CONTROLS = {
    'auto_exposure': {'value': 1, 'menu': {1: 'Manual Mode', 3: 'Aperture Priority Mode'}},
    'exposure_time_absolute': {'value': 39, 'min': 1, 'max': 10000, 'step': 1},
    'white_balance_automatic': {'value': 1, 'min': 0, 'max': 1},
    'gain': {'value': 10, 'min': 0, 'max': 255, 'step': 1},
}


class MappingTests(unittest.TestCase):
    def test_canonical_settings_including_unmeasured_upper_steps(self):
        # Explicit contract data, not a second implementation of the algorithm.
        cases = [(0.1, 1), (0.2, 2), (0.4, 4), (0.9, 9), (1.9, 19),
                 (3.9, 39), (7.8, 78), (15.6, 156), (31.2, 312), (62.5, 625),
                 (125, 1250), (250, 2500), (500, 5000), (1000, 10000)]
        for requested, expected in cases:
            with self.subTest(requested=requested):
                self.assertEqual(snap_lifecam_exposure(requested), expected)

    def test_nearest_and_measured_bad_neighbors(self):
        for requested, expected in [(0.6, 4), (0.7, 9), (0.3, 2), (3.8, 39),
                                    (4.0, 39), (7.7, 78), (7.9, 78),
                                    (15.5, 156), (15.7, 156), (0.651, 9), (0.649, 4)]:
            with self.subTest(requested=requested):
                self.assertEqual(snap_lifecam_exposure(requested), expected)

    def test_all_exact_midpoints_select_lower(self):
        for requested, expected in [(0.15, 1), (0.3, 2), (0.65, 4), (1.4, 9),
                                    (2.9, 19), (5.85, 39), (11.7, 78), (23.4, 156),
                                    (46.85, 312), (93.75, 625), (187.5, 1250),
                                    (375, 2500), (750, 5000)]:
            with self.subTest(requested=requested):
                self.assertEqual(snap_lifecam_exposure(requested), expected)

    def test_invalid_values_do_not_silently_clamp_native_range(self):
        for value in (0, -1, 0.099, 1000.1, float('nan'), float('inf'), 'bad', None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                snap_lifecam_exposure(value)

    def test_requested_and_applied_terminology(self):
        mapping = select_exposure_mapping(CAMERA, CONTROLS, platform='linux')
        self.assertEqual(exposure_mapping_notices(mapping, 0.6, 4), [
            'Requested exposure: 0.600 ms',
            'Applied exposure setting: 0.400 ms (V4L2 raw 4)',
            'Camera quirk: LifeCam exponential exposure mapping'])
        self.assertEqual(exposure_mapping_notices(mapping, 0.4, 4), [])
        self.assertEqual(exposure_mapping_notices(mapping, None, None), [])
        self.assertEqual(exposure_mapping_notices(None, 0.6, 6), [])


class ActivationTests(unittest.TestCase):
    def test_expected_identity_and_signature_activate_without_name_or_path_dependency(self):
        for name, device in [('unrelated name', '/dev/video2'), ('LifeCam Studio', '/dev/video17')]:
            camera = dict(CAMERA, name=name, device=device)
            mapping = select_exposure_mapping(camera, CONTROLS, platform='linux')
            self.assertTrue(mapping.active)
            self.assertEqual(mapping.map_ms(0.6), 4)
            self.assertEqual(mapping.diagnostic()['signature'], {'min': 1, 'max': 10000, 'step': 1})

    def test_other_platform_backend_and_hardware_are_excluded(self):
        cases = [('win32', 'v4l2', '045e:0772'), ('win32', 'dshow', '045e:0772'),
                 ('linux', 'dshow', '045e:0772'), ('darwin', 'v4l2', '045e:0772'),
                 ('linux', 'v4l2', '32e4:5234'), ('linux', 'v4l2', '046d:082d'),
                 ('linux', 'v4l2', '045e:0779'), ('linux', 'v4l2', '045e:075d'),
                 ('linux', 'v4l2', '')]
        for platform, backend, key in cases:
            with self.subTest(platform=platform, backend=backend, key=key):
                self.assertIsNone(select_exposure_mapping(dict(CAMERA, key=key, name='LifeCam Studio'),
                                                         CONTROLS, platform=platform, backend=backend))

    def test_each_signature_mismatch_is_explicitly_inactive(self):
        variants = [{}, {'exposure_absolute': CONTROLS['exposure_time_absolute']}]
        for key, value in [('min', 0), ('max', 20000), ('step', 2), ('step', None)]:
            controls = deepcopy(CONTROLS)
            controls['exposure_time_absolute'][key] = value
            variants.append(controls)
        for controls in variants:
            with self.subTest(controls=controls):
                mapping = select_exposure_mapping(CAMERA, controls, platform='linux')
                self.assertFalse(mapping.active)
                self.assertIn('disabled', mapping.reason)
                self.assertIn('observed', mapping.reason)
                self.assertEqual(exposure_mapping_notices(mapping, 0.6, 6), [mapping.reason])


@unittest.skipUnless(HAS_IMAGES, 'Capture dependencies required')
class ControlTests(unittest.TestCase):
    def setUp(self):
        self.native = deepcopy(CONTROLS)
        self.writes = []
        self.settings = {'resolution': {'width': 16, 'height': 12},
                         'stream': {'fourcc': 'YUYV', 'fps': 30},
                         'exposure': {'auto': False, 'exposure_ms': 0.6},
                         'white_balance': {'auto': True}}
        self.fail_once = None
        def write(camera, name, value):
            self.writes.append((name, value))
            if self.fail_once == (name, value):
                self.fail_once = None
                return False
            self.native[name]['value'] = value
            return True
        for patcher in (patch('camera_shared.backends.usb.controls.select_exposure_mapping',
                              side_effect=lambda camera, controls, **kw: select_exposure_mapping(camera, controls, platform='linux', **kw)),
                        patch('camera_shared.backends.usb.camera_usb.get_controls', side_effect=lambda *_: deepcopy(self.native)),
                        patch('camera_shared.backends.usb.camera_usb.set_control', side_effect=write)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.adapter = CameraControls(CAMERA, None, True)

    def test_startup_and_live_write_mapped_raw_preserve_intent(self):
        actual = self.adapter.apply(self.settings)
        self.assertIn(('exposure_time_absolute', 4), self.writes)
        self.assertNotIn(('exposure_time_absolute', 6), self.writes)
        self.assertEqual(self.settings['exposure']['exposure_ms'], 0.6)
        self.assertEqual(self.adapter.settings['exposure']['exposure_ms'], 0.6)
        self.assertEqual(actual['exposure_requested_ms'], 0.6)
        self.assertEqual(actual['exposure_applied_setting_ms'], 0.4)
        self.assertEqual(actual['exposure_raw'], 4)
        reply = self.adapter.change('exposure', 0.7)
        self.assertEqual(reply['result'], 'OK')
        self.assertIn(('exposure_time_absolute', 9), self.writes)
        self.assertEqual(reply['settings']['exposure']['exposure_ms'], 0.7)
        self.assertIn('Applied exposure setting: 0.900 ms (V4L2 raw 9)', reply['notices'])
        self.assertEqual(reply['values']['exposure_raw'], 9)

    def test_auto_does_not_map_or_write_exposure_and_readback_is_not_sensor_time(self):
        self.adapter.apply(self.settings)
        self.writes.clear()
        reply = self.adapter.change('exposure', 'auto')
        self.assertEqual(reply['result'], 'OK')
        self.assertFalse(any(name == 'exposure_time_absolute' for name, _ in self.writes))
        self.assertEqual(self.native['auto_exposure']['value'], 3)
        self.assertIsNone(reply['values']['exposure_ms'])
        self.assertIsNone(reply['values']['exposure_requested_ms'])
        self.assertIsNone(reply['values']['exposure_applied_setting_ms'])
        self.assertIsNone(reply['values']['exposure_quirk'])
        self.assertEqual(reply['values']['exposure_raw'], 4)
        self.assertEqual(reply['values']['exposure_readback_semantics'], 'auto-seed-setting-not-integration-time')
        self.assertEqual(reply['notices'], [])

    def test_bad_readback_is_rejected_even_for_canonical_write(self):
        with patch('camera_shared.backends.usb.camera_usb.set_control', return_value=True):
            with self.assertRaisesRegex(RuntimeError, 'verification failed'):
                self.adapter.apply(self.settings)
        self.assertEqual(self.adapter.settings, {})

    def test_failed_change_restores_prior_mapped_setting_and_original_request(self):
        self.adapter.apply(self.settings)
        self.fail_once = ('exposure_time_absolute', 9)
        reply = self.adapter.change('exposure', 0.7)
        self.assertEqual(reply['result'], 'ROLLED_BACK')
        self.assertEqual(reply['settings']['exposure']['exposure_ms'], 0.6)
        self.assertEqual(reply['values']['exposure_applied_setting_ms'], 0.4)
        self.assertEqual(self.native['exposure_time_absolute']['value'], 4)

    def test_unrelated_cameras_keep_ordinary_conversion_and_no_notices(self):
        for key in ('32e4:5234', '046d:082d', '045e:0779'):
            with self.subTest(key=key):
                adapter = CameraControls(dict(CAMERA, key=key), None, True)
                values = adapter.apply(self.settings)
                self.assertEqual(self.native['exposure_time_absolute']['value'], 6)
                self.assertEqual(values['exposure_ms'], 0.6)
                self.assertNotIn('exposure_quirk', values)
                self.assertEqual(adapter.notices(), [])
                self.assertEqual(adapter.diagnostics(), {})
                self.assertEqual(adapter.change('exposure', 'auto')['values']['exposure_ms'], 0.6)
                with self.assertRaisesRegex(ValueError, '0.1 ms'):
                    adapter.change('exposure', 0.65)

    def test_changed_signature_is_diagnosed_and_uses_ordinary_raw(self):
        self.native['exposure_time_absolute']['max'] = 20000
        actual = self.adapter.apply(self.settings)
        self.assertEqual(self.native['exposure_time_absolute']['value'], 6)
        self.assertEqual(actual['exposure_applied_setting_ms'], 0.6)
        self.assertIsNone(actual['exposure_quirk'])
        self.assertFalse(self.adapter.diagnostics()['exposure_mapping']['active'])
        self.assertIn('disabled', self.adapter.notices()[0])

    def test_windows_conversion_and_writes_are_unchanged(self):
        from camera_shared.backends.usb import camera_usb_windows as win
        self.assertEqual(win.exposure_ms_to_raw(0.6), -11)
        self.assertEqual(win.exposure_ms_to_raw(7.8125), -7)
        self.assertEqual(win.exposure_raw_to_ms(-7), 7.8125)
        caps = {'exposure': {'min': -13, 'max': -1, 'step': 1, 'caps': 3},
                'white_balance_temperature': {'caps': 3}}
        with patch.object(win, 'get_control_capabilities', return_value=caps), \
             patch.object(win, 'set_exposure_ms') as manual, \
             patch.object(win, 'set_auto_white_balance'), \
             patch.object(win, 'set_auto_exposure') as auto, \
             patch.object(win, 'read_runtime_controls', return_value=dict(exposure_ms=0.48828125, gain_raw=None, wb_temperature=None)):
            adapter = CameraControls(CAMERA, object(), False)
            adapter.apply(self.settings)
            manual.assert_called_once_with(adapter.cap, 0.6, caps)
            self.assertEqual(adapter.diagnostics(), {})
            self.assertEqual(adapter.notices(), [])
            adapter.change('exposure', 'auto')
            auto.assert_called_once_with(CAMERA, True)

    def test_worker_and_session_metadata_keep_both_values(self):
        from camera_shared.backends.usb.acquisition import _worker
        from tlcam.config import resolve
        from tlcam.storage import SessionStorage
        from test_usb import Pipe
        props = {cv2.CAP_PROP_FRAME_WIDTH: 16, cv2.CAP_PROP_FRAME_HEIGHT: 12,
                 cv2.CAP_PROP_FPS: 30, cv2.CAP_PROP_FOURCC: cv2.VideoWriter_fourcc(*'YUYV')}
        cap = Mock()
        cap.get.side_effect = lambda prop: props[prop]
        cap.read.return_value = (True, np.full((12, 16, 3), 80, np.uint8))
        pipe = Pipe()
        with patch('cv2.VideoCapture', return_value=cap), \
             patch('camera_shared.backends.usb.camera_usb.get_capture_target', return_value={'backend': 'v4l2', 'device': CAMERA['device']}):
            _worker(pipe, CAMERA, self.settings)
        self.assertEqual([tag for tag, _ in pipe.sent], ['ready', 'frame', 'readback'])
        info = pipe.sent[0][1]
        self.assertEqual(info['mode']['fps'], 30)  # Mapping did not lower FPS.
        self.assertIn('Requested exposure: 0.600 ms', info['warnings'])
        self.assertIn('Applied exposure setting: 0.400 ms (V4L2 raw 4)', info['warnings'])
        self.assertTrue(info['control_diagnostics']['exposure_mapping']['active'])
        with tempfile.TemporaryDirectory() as tmp:
            resolved = resolve(cwd=tmp, overrides={'camera': {'selector': {'key': CAMERA['key']}, 'settings': self.settings}})
            store = SessionStorage(resolved, CAMERA, info)
            try:
                store.readback(None, '', info['controls'], info['source'])
                doc = json.loads(store.meta_path.read_text())
                self.assertEqual(doc['settings']['camera']['settings']['exposure']['exposure_ms'], 0.6)
                self.assertEqual(doc['session']['hardware']['controls']['exposure_applied_setting_ms'], 0.4)
                with Path(store.values.full_path).open() as stream:
                    values = {row['parameter']: row['value'] for row in csv.DictReader(stream)}
                self.assertEqual(values['exposure_requested_ms'], '0.6')
                self.assertEqual(values['exposure_applied_setting_ms'], '0.4')
                self.assertEqual(values['exposure_raw'], '4')
            finally:
                store.close()

    def test_interactive_midpoint_is_kept_as_user_request(self):
        from test_interactive import MODES
        from tlcam.config import resolve
        from tlcam.interactive import setup
        with tempfile.TemporaryDirectory() as tmp:
            output = []
            def read(prompt):
                return '0.65' if prompt.startswith('Exposure time') else ''
            with patch('tlcam.interactive.sys.platform', 'linux'), \
                 patch('tlcam.interactive.usb.discover_cameras', return_value=[CAMERA]), \
                 patch('tlcam.interactive.usb.get_modes', return_value=MODES):
                resolved = setup(resolve(cwd=tmp), read=read, write=output.append)
            self.assertEqual(resolved.settings['camera']['settings']['exposure']['exposure_ms'], 0.65)
            self.assertTrue(any('ties: lower' in line for line in output))

    def test_real_capture_loop_live_notices_csv_history_and_auto_status(self):
        from capture_common.clock import SessionClock
        from tlcam.config import resolve
        from tlcam.runtime import capture_loop
        from tlcam.storage import SessionStorage
        from test_runtime import VirtualTime, FakeCamera
        from test_live_integration import ScriptedTerminal
        vt=VirtualTime()
        adapter=self.adapter
        initial=adapter.apply(self.settings)
        class Camera(FakeCamera):
            def change(self, action, value, *, deadline):
                reply=adapter.change(action,value)
                reply['at']=vt.now()
                return reply
            def readback(self, *, deadline):
                return dict(at=vt.now(),values=adapter.readback(),source=adapter.source)
        camera=Camera(vt)
        ui=ScriptedTerminal(vt,[(0,'exp 0.7 ns'),(.2,'status'),(.8,'exp auto ns'),(1.1,'status')])
        with tempfile.TemporaryDirectory() as tmp:
            resolved=resolve(cwd=tmp,overrides={'camera':{'selector':{'key':CAMERA['key']},'settings':self.settings},
                                              'capture':{'interval_s':.5,'max_frames':4},'output':{'format':'png'}})
            store=SessionStorage(resolved,CAMERA,dict(controls=initial,source=adapter.source))
            try:
                store.readback(None,'',initial,adapter.source)
                machine=capture_loop(resolved.settings,camera,store,SessionClock(counter=vt.now),vt,terminal=ui)
                self.assertEqual(machine.saved,4)
                text=ui.stream.getvalue()
                self.assertIn('Requested exposure: 0.700 ms',text)
                self.assertIn('Applied exposure setting: 0.900 ms (V4L2 raw 9)',text)
                self.assertIn('AE seed/setting; integration time unknown',text)
                with Path(store.logs['events'].full_path).open() as stream:
                    events=list(csv.DictReader(stream))
                notices=[row['detail'] for row in events if row['event']=='control_notice']
                self.assertIn('Requested exposure: 0.700 ms',notices)
                self.assertIn('Applied exposure setting: 0.900 ms (V4L2 raw 9)',notices)
                with Path(store.values.full_path).open() as stream:
                    rows=list(csv.DictReader(stream))
                self.assertTrue(any(row['parameter']=='exposure_requested_ms' and row['value']=='0.7' for row in rows))
                self.assertTrue(any(row['parameter']=='exposure_applied_setting_ms' and row['value']=='0.9' for row in rows))
                self.assertTrue(any(row['parameter']=='exposure_ms' and row['value']=='' for row in rows))
                doc=json.loads(store.meta_path.read_text())
                history=doc['history']['settings']
                self.assertEqual(history[1]['settings']['exposure']['exposure_ms'],0.7)
                self.assertEqual(history[1]['readback']['exposure_applied_setting_ms'],0.9)
                self.assertEqual(history[2]['settings']['exposure']['auto'],True)
                self.assertIsNone(history[2]['readback']['exposure_ms'])
            finally:
                store.close()

    def test_reopen_changed_signature_disables_mapping_and_logs_reason(self):
        from capture_common.clock import SessionClock
        from camera_shared.errors import AcquisitionError
        from camera_shared.settle import settle
        from tlcam.config import resolve
        from tlcam.runtime import capture_loop
        from tlcam.storage import SessionStorage
        from test_runtime import VirtualTime, FakeCamera
        from test_live_integration import ScriptedTerminal
        vt=VirtualTime()
        adapter=self.adapter
        initial=adapter.apply(self.settings)
        class BrokenCamera(FakeCamera):
            def get(self, *, deadline):
                raise AcquisitionError('stream disconnected')
        def reopen():
            self.native['exposure_time_absolute']['max']=20000
            reopened=CameraControls(CAMERA,None,True)
            values=reopened.apply(self.settings)
            camera=FakeCamera(vt)
            camera.info=dict(controls=values,source=reopened.source,
                             warnings=reopened.notices(),control_diagnostics=reopened.diagnostics())
            return camera
        ui=ScriptedTerminal(vt,[])
        with tempfile.TemporaryDirectory() as tmp:
            resolved=resolve(cwd=tmp,overrides={'camera':{'selector':{'key':CAMERA['key']},'settings':self.settings},
                                              'capture':{'interval_s':.5,'max_frames':2},'output':{'format':'png'}})
            store=SessionStorage(resolved,CAMERA,dict(controls=initial,source=adapter.source))
            try:
                with patch('tlcam.runtime.settle',side_effect=lambda *args,**kw:settle(*args,**kw,counter=vt.now)):
                    machine=capture_loop(resolved.settings,BrokenCamera(vt),store,SessionClock(counter=vt.now),vt,
                                         terminal=ui,reopen=reopen)
                self.assertEqual(machine.saved,2)
                self.assertEqual(self.native['exposure_time_absolute']['value'],6)
                self.assertIn('LifeCam exponential exposure mapping disabled',ui.stream.getvalue())
                with Path(store.logs['events'].full_path).open() as stream:
                    rows=list(csv.DictReader(stream))
                self.assertTrue(any(row['event']=='control_diagnostics' and "'active': False" in row['detail'] for row in rows))
                self.assertTrue(any(row['event']=='control_notice' and 'disabled' in row['detail'] for row in rows))
            finally:
                store.close()


if __name__ == '__main__':
    unittest.main()
