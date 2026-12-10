import csv
from copy import deepcopy
import io
import json
import os
import sys
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from capture_common.clock import SessionClock
from tlcam.config import resolve
from tlcam.runtime import capture_loop, Preview, open_startup_preview, ask_start_capture, require_capture_support, run
from camera_shared.settle import settle
from tlcam.storage import SessionStorage, atomic_bytes
from camera_shared.backends.usb.acquisition import AcquisitionError, USBCamera
from camera_shared.roi_common import create_roi
from capture_common.logfile import DataLog

try:
    import numpy as np
    from PIL import Image
    import cv2
    HAS_IMAGES=True
except ImportError:
    HAS_IMAGES=False


class VirtualTime:
    def __init__(self): self.t=100.; self.stopped=False
    def now(self): return self.t
    def wait(self,delay): self.t+=max(delay,1e-9)
    def is_set(self): return self.stopped


class FakeCamera:
    def __init__(self,vt,frames=None,fail=False):
        self.vt=vt; self.seq=0; self.closed=False; self.frames=frames; self.fail=fail
    def get(self,*,deadline):
        if self.fail: raise AcquisitionError('unplugged, "test"\nnext line')
        self.vt.t+=.02
        self.seq+=1
        pixels=np.full((12,16,3),42,dtype=np.uint8) if self.frames is None else self.frames(self.seq)
        return (1,self.seq),self.vt.t,pixels
    def readback(self,*,deadline):
        self.vt.t+=.15
        return dict(at=self.vt.t,values=dict(exposure_ms=20,gain=128,ct=5000,rgain=None,bgain=None),source='test-camera')
    def close(self): self.closed=True


def blocked_worker(pipe,camera,settings):
    pipe.send(('ready',{}))
    time.sleep(30)


class ProcessTests(unittest.TestCase):
    def test_blocked_backend_can_be_terminated(self):
        cam=USBCamera({}, {}, worker=blocked_worker,timeout=5)
        start=time.perf_counter()
        with self.assertRaises(AcquisitionError): cam.get(deadline=start+.03)
        cam.close()
        self.assertFalse(cam.process.is_alive())
        self.assertLess(time.perf_counter()-start,3)
        cam.close()


@unittest.skipUnless(HAS_IMAGES,'Install capture dependencies for image integration tests')
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.root=Path(self.tmp.name)
        self.r=resolve(cwd=self.root,overrides={'camera':{'selector':{'device':'/dev/video-test'},'settings':{
            'name':'Test camera','resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},
            'exposure':{'auto':False,'exposure_ms':20},'white_balance':{'auto':True}}},
            'capture':{'interval_s':.5,'max_frames':4},'output':{'format':'png','prefix':'sample-'}})
    def tearDown(self): self.tmp.cleanup()
    def storage(self):
        return SessionStorage(self.r,{'device':'test'},dict(controls={},source='test'))
    def test_preview_opens_before_capture_from_real_camera_frame(self):
        vt=VirtualTime();cam=FakeCamera(vt)
        preview=Preview(True,2);messages=[];preview.report=messages.append
        with patch.dict(os.environ,{'DISPLAY':':test-display'},clear=True), \
             patch('cv2.namedWindow'),patch('cv2.resizeWindow') as resize,patch('cv2.imshow') as show, \
             patch('cv2.waitKey',return_value=-1) as poll,patch('cv2.destroyWindow'):
            open_startup_preview(preview,cam,self.r.settings)
            self.assertEqual(cam.seq,1)
            self.assertIsNotNone(preview.window)
            self.assertEqual(show.call_args.args[1].shape,(720,960,3))
            resize.assert_called_once_with(preview.window,960,720)
            self.assertGreaterEqual(poll.call_count,11)
            if sys.platform.startswith('linux'):self.assertEqual(os.environ['NO_AT_BRIDGE'],'1')
            self.assertTrue(any('opened' in message for message in messages))
            self.assertEqual(preview.last,float('-inf'))
            preview.close()

    def test_preview_gui_failure_is_reported_before_capture(self):
        vt=VirtualTime();cam=FakeCamera(vt)
        preview=Preview(True,2);messages=[];preview.report=messages.append
        with patch.dict(os.environ,{},clear=True),patch('tlcam.runtime.sys.platform','linux'):
            open_startup_preview(preview,cam,self.r.settings)
        self.assertFalse(preview.enabled)
        self.assertEqual(cam.seq,1)
        self.assertIn('no graphical display',messages[0])
    def test_preview_does_not_close_on_unreliable_visibility_readback(self):
        vt=VirtualTime();cam=FakeCamera(vt)
        preview=Preview(True,2)
        with patch.dict(os.environ,{'DISPLAY':':test-display'}),patch('cv2.namedWindow'),patch('cv2.resizeWindow'),\
             patch('cv2.imshow'),patch('cv2.waitKey',return_value=-1),\
             patch('cv2.getWindowProperty',return_value=0) as visibility,\
             patch('cv2.destroyWindow') as close:
            open_startup_preview(preview,cam,self.r.settings)
            preview.opened_at=time.perf_counter()-10
            for _ in range(5):preview.poll()
            self.assertIsNotNone(preview.window)
            visibility.assert_not_called()
            close.assert_not_called()
            preview.close()
    def test_start_question_keeps_preview_alive(self):
        vt=VirtualTime();cam=FakeCamera(vt)
        class PreviewDouble:
            window='test';fps=20;last=0
            polls=0;shown=0
            def poll(self):self.polls+=1
            def show_raw(self,frame,now,settings):self.shown+=1
        preview=PreviewDouble()
        def answer(prompt):
            time.sleep(.14)
            return 'y'
        self.assertEqual(ask_start_capture(preview,cam,self.r.settings,threading.Event(),read=answer),'y')
        self.assertGreater(preview.polls,2)
        self.assertGreaterEqual(preview.shown,1)
        self.assertEqual(preview.last,float('-inf'))
    def test_active_settings_summary_is_printed_just_before_start_question(self):
        vt=VirtualTime();cam=FakeCamera(vt)
        cam.info={'controls':{},'source':'fake'}
        out=io.StringIO();seen=[]
        def answer(preview,hardware,settings,stop):
            seen.append(out.getvalue())
            return 'n'
        with patch('camera_shared.backends.usb.backend.select_camera',return_value={'device':'/dev/video-test'}),\
             patch('camera_shared.backends.usb.backend.USBCamera',return_value=cam),\
             patch('tlcam.runtime.settle',return_value={'stable':True,'frames':4}),\
             patch('tlcam.runtime.open_startup_preview'),\
             patch('tlcam.runtime.ask_start_capture',side_effect=answer),\
             patch('tlcam.runtime.sys.stdin.isatty',return_value=True),\
             patch('sys.stdout',out):
            self.assertEqual(run(self.r),0)
        self.assertEqual(len(seen),1)
        self.assertIn('Active capture settings\n\ntlcam-usb.py',seen[0])
        self.assertIn('Exposure: manual, 20 ms',seen[0])
        self.assertIn('White balance: automatic',seen[0])
        self.assertIn('ROI: full frame',seen[0])
        self.assertIn('Preview: enabled',seen[0])
        self.assertTrue(seen[0].endswith('\n\n'))
    def test_real_encode_roi_files_csv_and_first_json(self):
        self.r.settings['roi']=create_roi(16,12,1,2,7,5,arbitrary_dimensions=True,adjustment="none")
        vt=VirtualTime();cam=FakeCamera(vt)
        clock=SessionClock(counter=vt.now,wall=lambda:1778506476.000016+vt.t-100)
        store=self.storage()
        try:
            machine=capture_loop(self.r.settings,cam,store,clock,vt)
            self.assertEqual(machine.saved,4)
            images=list(csv.DictReader(io.StringIO(Path(store.images.full_path).read_text())))
            self.assertEqual(len(images),4)
            self.assertEqual(images[0]['timestamp'],'1778506476.000016')
            self.assertEqual([r['number'] for r in images],['1','2','3','4'])
            self.assertEqual([r['filename'] for r in images],[f'sample-{i:04}.png' for i in range(1,5)])
            for row in images:
                with Image.open(store.directory/row['filename']) as im:
                    self.assertEqual(im.size,(7,5)) # odd ROI must remain unchanged
                self.assertAlmostEqual(float(row['latency_s']),.02)
            snapshots=list(store.directory.glob('*-first-image.json'))
            self.assertEqual(len(snapshots),1)
            data=json.loads(store.meta_path.read_text())
            self.assertEqual(data['session']['counters']['images'],4)
            self.assertEqual(data['session']['stop_reason'],'max_frames')
            expected = self.r.document()['settings']
            expected['camera']['selector'] = {}
            expected['output']['base_dir'] = '.'
            expected['output']['copyright'] = ''
            self.assertEqual(data['settings'], expected)
            self.assertNotIn(str(self.root), json.dumps(data))
            vals=list(csv.DictReader(io.StringIO(Path(store.values.full_path).read_text())))
            exposures=[v for v in vals if v['parameter']=='exposure_ms']
            self.assertEqual(len(exposures),1)
            self.assertEqual(exposures[0]['number'],'')
            self.assertTrue(cam.closed)
        finally: store.close()
    def test_long_interval_preview_refreshes_without_extra_saved_images(self):
        self.r.settings['capture'].update(interval_s=8,max_frames=2)
        vt=VirtualTime();cam=FakeCamera(vt)
        clock=SessionClock(counter=vt.now)
        store=self.storage();shown=[]
        preview=Preview(True,2)
        def show(pixels,now):
            shown.append(now)
            preview.last=now
        preview.show=show
        preview.poll=lambda:None
        try:
            m=capture_loop(self.r.settings,cam,store,clock,vt,preview=preview)
            rows=list(csv.DictReader(io.StringIO(Path(store.images.full_path).read_text())))
            self.assertEqual(m.saved,2)
            self.assertEqual(len(rows),2)
            self.assertGreater(len(shown),3)
            self.assertTrue(any(1<s<4 for s in shown))
            self.assertAlmostEqual(float(rows[1]['time']),8,delta=.06)
            self.assertEqual(m.dropped,0)
        finally:store.close()
    def test_fov_preview_toggle_preserves_roi_saved_images(self):
        self.r.settings['roi']=create_roi(16,12,1,2,7,5,arbitrary_dimensions=True,adjustment='none')
        self.r.settings['capture']['max_frames']=2
        raw=np.arange(12*16*3,dtype=np.uint8).reshape(12,16,3)
        vt=VirtualTime();cam=FakeCamera(vt,frames=lambda _:raw.copy())
        preview=Preview(True,2);shown=[];keys=iter([32])
        preview._display=lambda pixels:shown.append(pixels.copy())
        store=self.storage()
        try:
            with patch.dict(os.environ,{'DISPLAY':':test-display'}),patch('cv2.namedWindow'),patch('cv2.resizeWindow'),\
                 patch('cv2.destroyWindow'),patch('cv2.waitKey',side_effect=lambda _:next(keys,-1)):
                m=capture_loop(self.r.settings,cam,store,SessionClock(counter=vt.now),vt,preview=preview)
            self.assertEqual(m.saved,2)
            self.assertEqual(shown[0].shape,(5,7,3))
            self.assertTrue(all(frame.shape==raw.shape for frame in shown[1:]))
            self.assertGreaterEqual(len(shown),3)
            for path in store.directory.glob('sample-*.png'):
                np.testing.assert_array_equal(cv2.imread(str(path)),raw[2:7,1:8])
        finally:store.close()

    def test_preview_fullscreen_toggles_and_escape_only_closes_preview(self):
        preview=Preview(True,2)
        with patch.dict(os.environ,{'DISPLAY':':test-display'}),patch('cv2.namedWindow') as named,\
             patch('cv2.imshow'),patch('cv2.waitKey',return_value=-1) as key,\
             patch('cv2.getWindowImageRect',return_value=(100,120,800,600)),\
             patch('cv2.setWindowProperty') as prop,patch('cv2.resizeWindow') as resize,\
             patch('cv2.moveWindow') as move,patch('cv2.destroyWindow') as destroy:
            preview.show_raw(np.zeros((12,16,3),np.uint8),0,self.r.settings)
            key.return_value=ord('F');preview.poll()
            self.assertTrue(preview.fullscreen)
            prop.assert_called_once_with(preview.window,cv2.WND_PROP_FULLSCREEN,cv2.WINDOW_FULLSCREEN)
            key.return_value=ord('f');preview.poll()
            self.assertFalse(preview.fullscreen)
            self.assertEqual(named.call_count,2)
            self.assertEqual(resize.call_count,2)
            resize.assert_called_with(preview.window,800,600)
            move.assert_called_once_with(preview.window,100,120)
            self.assertTrue(preview.enabled)
            self.assertEqual(preview.last,0) # toggles reuse the displayed frame
            key.return_value=27;preview.poll()
            self.assertFalse(preview.enabled)
            self.assertIsNone(preview.window)
    def test_latency_excludes_readback_and_slow_log_keeps_valid_slot(self):
        self.r.settings['capture'].update(interval_s=.5,timing_mode='strict',max_frames=2)
        vt=VirtualTime();cam=FakeCamera(vt)
        clock=SessionClock(counter=vt.now)
        store=self.storage()
        original=store.record_image
        def slow(row): original(row);vt.t+=.7
        store.record_image=slow
        try:
            m=capture_loop(self.r.settings,cam,store,clock,vt)
            rows=list(csv.DictReader(io.StringIO(Path(store.images.full_path).read_text())))
            self.assertAlmostEqual(float(rows[0]['latency_s']),.02)
            self.assertEqual(rows[1]['cycle'],'2')
            self.assertEqual(m.dropped,0)
            self.assertEqual(m.saved,2)
            self.assertEqual(rows[1]['timing_classification'],'DELAYED')
            self.assertEqual(m.timing_warnings,1)
        finally:store.close()
    def test_three_unique_camera_failures_not_three_layers(self):
        vt=VirtualTime();cam=FakeCamera(vt,fail=True)
        clock=SessionClock(counter=vt.now)
        store=self.storage();opens=[]
        from tlcam.terminal import Terminal
        output=io.StringIO();terminal=Terminal(False,stream=output)
        terminal.set_echo(False)
        def reopen(): opens.append(1);raise AcquisitionError('reopen failed')
        try:
            m=capture_loop(self.r.settings,cam,store,clock,vt,reopen=reopen,terminal=terminal)
            self.assertEqual(m.stopped,'camera_failures')
            self.assertEqual(len(opens),2)
            self.assertEqual(m.failed,1) # reopens are not capture cycles
            self.assertEqual(m.failures.count,3)
            rows=list(csv.DictReader(io.StringIO(Path(store.images.full_path).read_text())))
            self.assertEqual(rows[0]['status'],'ACQUISITION_ERROR')
            self.assertFalse(list(store.directory.glob('sample-*.png')))
            events=list(csv.DictReader(io.StringIO(Path(store.logs['events'].full_path).read_text())))
            self.assertIn('\n',events[0]['detail'])
            self.assertEqual([e['result'] for e in events if e['event'] in ('camera_error','camera_reopen_failed')],['ERROR']*3)
            text=output.getvalue()
            for count in (1,2,3):self.assertIn(f'Camera failure ({count}/3)',text)
            self.assertIn('during recovery open',text)
            self.assertIn('Camera failure limit reached (3/3)',text)
        finally:store.close()
    def test_settle_three_comparisons_needs_four_unique_frames(self):
        vt=VirtualTime();cam=FakeCamera(vt)
        result=settle(cam,self.r.settings['capture']['settle'],None,counter=vt.now)
        self.assertEqual(result,dict(stable=True,frames=4,comparisons=3))
    def test_settle_finite_seconds_even_unstable(self):
        vt=VirtualTime();cam=FakeCamera(vt,frames=lambda n:np.full((12,16,3),0 if n%2 else 200,np.uint8))
        s=dict(self.r.settings['capture']['settle'],timeout_s=.11)
        result=settle(cam,s,None,counter=vt.now)
        self.assertFalse(result['stable'])
        self.assertLessEqual(cam.seq,6)
    def test_missing_settle_frames_are_not_instability(self):
        vt=VirtualTime()
        with self.assertRaises(AcquisitionError):
            settle(FakeCamera(vt,fail=True),self.r.settings['capture']['settle'],None,counter=vt.now)
    def test_jpeg_artist_and_force_only_replaces_written_image(self):
        self.r.settings['output'].update(format='jpg',datetime_dir=False,artist='Kim')
        (self.root/'sample-0001.jpg').write_bytes(b'old 1')
        (self.root/'sample-0009.jpg').write_bytes(b'old 9')
        self.r.force=True
        store=self.storage()
        try:
            received = '2026-12-10T12:30:25.123456+02:00'
            store.save_image(1, np.full((12,16,3),42,np.uint8), received, 2)
            with Image.open(self.root/'sample-0001.jpg') as im:
                self.assertEqual(im.getexif()[315],'Kim')
                exif = im.getexif().get_ifd(34665)
                self.assertEqual(exif[36867], '2026:12:10 12:30:25')
                self.assertEqual(exif[36881], '+02:00')
                self.assertNotIn(33434, exif)
            self.assertEqual(store.document['settings']['output']['base_dir'], '.')
            self.assertEqual(store.document['session']['output_directory'], '.')
            self.assertEqual((self.root/'sample-0009.jpg').read_bytes(),b'old 9')
        finally:store.close()
    def test_nonforce_protects_late_collision(self):
        store=self.storage()
        try:
            target=store.directory/'sample-0001.png';target.write_bytes(b'other writer')
            with self.assertRaises(FileExistsError): store.save_image(1,np.zeros((12,16,3),np.uint8))
            self.assertEqual(target.read_bytes(),b'other writer')
        finally:store.close()
    def test_active_directory_lock_is_not_bypassed_by_force(self):
        self.r.settings['output']['datetime_dir']=False
        first=self.storage()
        try:
            self.r.force=True
            with self.assertRaises(OSError): self.storage()
        finally:first.close()
    def test_motion_is_supported(self):
        self.r.settings['detection']['enabled']=True
        require_capture_support(self.r.settings)


class CsvTests(unittest.TestCase):
    def test_same_timestamp_multiple_logs_and_quoted_multiline(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=DataLog(1778506476,tmp,'one','csv',subdirs=False,exclusive=True)
            b=DataLog(1778506476,tmp,'two','csv',subdirs=False,exclusive=True)
            for log in (a,b):
                log.write(['name','detail'])
                log.write(['sample,1','quote " and\nnewline'])
                with open(log.full_path,newline='') as f:
                    self.assertEqual(list(csv.reader(f)),[['name','detail'],['sample,1','quote " and\nnewline']])
    def test_atomic_write_preserves_old_target_and_removes_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'image.png';path.write_bytes(b'old')
            with self.assertRaises(FileExistsError):atomic_bytes(path,b'new')
            self.assertEqual(path.read_bytes(),b'old')
            self.assertEqual(len(list(Path(tmp).iterdir())),1)

if __name__=='__main__':unittest.main()
