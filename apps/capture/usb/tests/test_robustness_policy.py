"""Local failures, real small still publication and fake-clock schedules; no hardware."""
from copy import deepcopy
import errno
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from datetime import datetime
import csv
import cv2
import numpy as np
from capture_common.robustness import require_usable_output
from capture_common.clock import SessionClock
from camera_shared.camera_session import Reporter,CaptureRollbackError
from camera_shared.preview import Preview
import camera_shared.camera_session as still
import test_runtime as rt
import test_config_foundation as cfg
import test_camera_program_timelapse_adapter as phase

ROOT=Path(__file__).resolve().parents[1]

class StoragePolicyTests(unittest.TestCase):
    def test_local_encode_and_single_eio_destination_healthy(self):
        with tempfile.TemporaryDirectory() as tmp:
            for exc in (ValueError('encoding'),OSError(errno.EIO,'one write')):require_usable_output(exc,tmp)
            self.assertFalse(list(Path(tmp).iterdir()))
    def test_unavailable_storage_never_recoverable(self):
        for number in (errno.ENOSPC,errno.EDQUOT,errno.EROFS,errno.EACCES,errno.ENOENT):
            with tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(OSError):require_usable_output(OSError(number,'unavailable'),tmp)
    def test_probe_failure_stops(self):
        with tempfile.TemporaryDirectory() as tmp,patch('capture_common.robustness.tempfile.mkstemp',side_effect=OSError(errno.EIO,'disk unavailable')):
            with self.assertRaises(OSError):require_usable_output(OSError(errno.EIO,'write'),tmp)
    def test_collision_and_ambiguous_publication_stop(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'image';p.write_bytes(b'good')
            with self.assertRaises(RuntimeError):require_usable_output(ValueError('error after publication'),tmp,attempted_path=p)
            with self.assertRaises(FileExistsError):require_usable_output(FileExistsError('collision'),tmp)
            self.assertEqual(p.read_bytes(),b'good')
    def test_rollback_failure_and_invariants_not_suppressed(self):
        for exc in (CaptureRollbackError('failed rollback'),RuntimeError('internal invariant')):
            with self.assertRaises(type(exc)):require_usable_output(exc,'/unused')

class DirectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec=importlib.util.spec_from_file_location('robust_direct',ROOT/'camera-usb.py')
        cls.app=importlib.util.module_from_spec(spec);spec.loader.exec_module(cls.app)
    def run_direct(self,*,acquisition=None,encode=False,write=False,csv_mode=False,gui=False,roi=False,hard_write=False,rollback=False):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);wd=Path(tmp.name);out=wd/'out'
        settings={'name':'Test','resolution':{'width':100,'height':80},'stream':{'fourcc':'MJPG','fps':30},'exposure':{'auto':True},'white_balance':{'auto':True},'image':{'format':'png','quality':90},'transforms':{'rotate':0,'grayscale':False,'inverse':False}}
        tree=cfg.common.create_config('usb',defaults={},cameras={cfg.CAMERA['key']:settings})
        tree['capture']=deepcopy(self.app.CAPTURE_DEFAULTS);tree['capture']['preview']['enabled']=bool(gui)
        (wd/'camera.json').write_text(json.dumps(tree))
        args=self.app.parser().parse_args(['--output-dir',str(out),'--fov']+(['--csv'] if csv_mode else []))
        frame=np.full((80,100,3),43,np.uint8);holder={};messages=[];calls={'encode':0,'save':0,'crop':0}
        class Stream:
            actual={'width':100,'height':80,'fourcc':'MJPG','fps':30};error=None;closed=False
            def __init__(self,*a):self.sequence=0;holder['stream']=self
            def get(self,**kw):
                self.sequence+=1
                if holder.pop('retry',False):holder['events'].put('capture')
                if self.sequence==2 and acquisition:raise acquisition
                if self.sequence>2000:raise AssertionError('direct loop did not exit')
                time.sleep(.001)
                return self.sequence,time.monotonic(),datetime.now().astimezone(),frame
            def close(self):self.closed=True
        def ingress(events):holder['events']=events;events.put('capture')
        class Log(Reporter):
            def write(self,text):
                super().write(text);messages.append(text)
                if text.startswith('Shot failure:') and json.loads(text.split(': ',1)[1])['continued']:
                    holder['retry']=True
                if '  OK' in text and '.png' in text:holder['events'].put('q')
        original_encode=self.app.encode_image;original_save=self.app.save_capture;original_crop=self.app.crop_image
        def enc(*a,**kw):
            calls['encode']+=1
            if encode and calls['encode']==1:
                if encode=='opencv':raise cv2.error('one encoder failed')
                raise ValueError('one encode failed')
            return original_encode(*a,**kw)
        def save(*a,**kw):
            calls['save']+=1
            if hard_write:raise OSError(errno.ENOSPC,'full')
            if (write or rollback) and calls['save']==1:
                link=still.os.link
                def fail_meta(src,dst):
                    if str(dst).endswith('.json'):raise OSError(errno.EIO,'one metadata publish failed')
                    return link(src,dst)
                unlink=Path.unlink
                def remove(path,*args,**kwargs):
                    if rollback and path.suffix=='.png' and '.capture-incomplete-' not in str(path):raise OSError(errno.EIO,'rollback unavailable')
                    return unlink(path,*args,**kwargs)
                with patch.object(still.os,'link',side_effect=fail_meta),patch.object(Path,'unlink',remove):return original_save(*a,**kw)
            return original_save(*a,**kw)
        def crop(*a,**kw):
            calls['crop']+=1
            if roi and calls['crop']==1:raise ValueError('ROI exceeds capture frame bounds')
            return original_crop(*a,**kw)
        class BadGUI:
            fullscreen=False
            def __init__(self,*a):pass
            def show(self,*a):
                if gui!='property':raise cv2.error('GUI lost')
            def is_closed(self):raise cv2.error('GUI query lost')
            def close(self):pass
        controls={'auto_exposure':{'value':3},'white_balance_automatic':{'value':1}}
        modes=[{'width':100,'height':80,'pixel_format':'MJPG','fps':[30]}]
        with cfg.working(wd),patch.object(self.app.usb,'discover_cameras',return_value=[cfg.CAMERA]),patch.object(self.app.usb,'get_controls',return_value=controls),patch.object(self.app.usb,'get_modes',return_value=modes),patch.object(self.app,'requested_controls',return_value=[]),patch.object(self.app,'FrameStream',Stream),patch.object(self.app,'apply_settings',return_value={}),patch.object(self.app,'settle',return_value={}),patch.object(self.app,'read_controls',return_value={}),patch.object(self.app,'terminal_reader',side_effect=ingress),patch.object(self.app.sys.stdin,'isatty',return_value=True),patch.object(self.app,'encode_image',side_effect=enc),patch.object(self.app,'save_capture',side_effect=save),patch.object(self.app,'crop_image',side_effect=crop),patch.object(self.app,'PreviewWindow',BadGUI),patch.object(self.app.cv2,'waitKey',return_value=-1):
            log=Log()
            try:
                try:result=self.app.run(args,log)
                except Exception as exc:result=exc
            finally:log.close()
        self.assertTrue(holder['stream'].closed)
        return result,out,messages
    def check_local(self,**kw):
        result,out,messages=self.run_direct(**kw);self.assertEqual(result,0)
        shots=[json.loads(x.split(': ',1)[1]) for x in messages if x.startswith('Shot failure:')]
        self.assertEqual(len(shots),1);self.assertTrue(shots[0]['continued']);self.assertEqual(shots[0]['status'],'failed')
        self.assertTrue(shots[0]['timestamp']);self.assertTrue(shots[0]['output'])
        self.assertEqual(len(list(out.glob('*.png'))),1);self.assertEqual(len(list(out.glob('usbcam-*.json'))),1)
        self.assertFalse(list(out.glob('.capture-incomplete-*')))
        return shots[0],out
    def test_failed_acquisition_next_shot_succeeds(self):self.assertEqual(self.check_local(acquisition=TimeoutError('one frame unavailable'))[0]['category'],'acquisition')
    def test_encode_failure_next_shot_succeeds(self):self.assertEqual(self.check_local(encode=True)[0]['category'],'encode')
    def test_opencv_encode_failure_next_shot_succeeds(self):self.assertEqual(self.check_local(encode='opencv')[0]['category'],'encode')
    def test_write_rollback_next_shot_succeeds(self):self.assertEqual(self.check_local(write=True)[0]['category'],'transaction')
    def test_csv_rollback_next_shot_succeeds(self):
        shot,out=self.check_local(write=True,csv_mode=True);self.assertEqual(len(list(out.glob('*.csv'))),1)
    def test_invalid_roi_is_local(self):self.assertEqual(self.check_local(roi=True)[0]['category'],'roi')
    def test_preview_fault_does_not_prevent_snapshot(self):
        result,out,messages=self.run_direct(gui=True)
        self.assertEqual(result,0);self.assertEqual(len(list(out.glob('*.png'))),1)
        self.assertTrue(any('Preview unavailable; still capture continues' in x for x in messages))
    def test_preview_property_fault_keeps_snapshot_alive(self):
        result,out,messages=self.run_direct(gui='property')
        self.assertEqual(result,0);self.assertEqual(len(list(out.glob('*.png'))),1)
        self.assertTrue(any('GUI query lost' in x for x in messages))
    def test_hard_source_still_stops(self):
        result,out,_=self.run_direct(acquisition=RuntimeError('camera disconnected'))
        self.assertIsInstance(result,RuntimeError);self.assertFalse(list(out.glob('*.png')))
    def test_real_rollback_failure_stops_and_retains_evidence(self):
        result,out,messages=self.run_direct(rollback=True)
        self.assertIsInstance(result,CaptureRollbackError)
        self.assertFalse(list(out.glob('usbcam-*.json')))
        self.assertTrue(list(out.glob('.capture-incomplete-*')))
        self.assertFalse(json.loads(next(x for x in messages if x.startswith('Shot failure:')).split(': ',1)[1])['continued'])
    def test_hard_storage_stops(self):
        result,out,messages=self.run_direct(hard_write=True)
        self.assertIsInstance(result,OSError);self.assertFalse(list(out.glob('*.png')))
        self.assertFalse(json.loads(next(x for x in messages if x.startswith('Shot failure:')).split(': ',1)[1])['continued'])

class TimelapseTests(unittest.TestCase):
    def run_loop(self,*,bad=(3,),n=100,slow=False,hard=False,acquisition=False,preview=False,write=False,unrecoverable=False):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);root=Path(tmp.name)
        resolved=rt.resolve(cwd=root,overrides={'camera':{'selector':{'device':'test'},'settings':{'resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},'exposure':{'auto':False,'exposure_ms':20},'white_balance':{'auto':True}}},'capture':{'interval_s':1,'duration_s':n,'max_frames':None},'preview':{'enabled':preview},'output':{'format':'png'}})
        vt=rt.VirtualTime();clock=SessionClock(counter=vt.now);camera=rt.FakeCamera(vt)
        store=rt.SessionStorage(resolved,{},dict(controls={},source='fake'));self.addCleanup(store.close)
        save=store.save_image;count=0
        def saving(number, pixels, *metadata):
            nonlocal count
            count+=1
            if count in bad:
                if slow:vt.t+=2.5
                if hard:raise OSError(errno.ENOSPC,'full')
                if write:raise OSError(errno.EIO,'one file write failed')
                raise ValueError('one image encode failed')
            return save(number, pixels, *metadata)
        store.save_image=saving
        get=camera.get
        def acquiring(**kw):
            if camera.seq==2 and acquisition:
                camera.seq+=1;raise rt.AcquisitionError('temporary source unavailable')
            return get(**kw)
        camera.get=acquiring
        p=Preview(preview,2);p.report=lambda x:None
        from tlcam.terminal import Terminal
        terminal=Terminal(False,stream=io.StringIO());terminal.set_echo(False)
        with patch('tlcam.runtime.settle',return_value={'stable':True,'frames':4}),patch('cv2.namedWindow',side_effect=cv2.error('display failure')),patch.dict('os.environ',{'DISPLAY':':fake'}):
            try:m=rt.capture_loop(resolved.settings,camera,store,clock,vt,terminal=terminal,preview=p,reopen=lambda:(_ for _ in ()).throw(rt.AcquisitionError('permanent disconnect')) if unrecoverable else rt.FakeCamera(vt))
            except Exception as exc:m=exc
        with Path(store.images.full_path).open() as f:rows=list(csv.DictReader(f))
        return m,store,rows
    def test_100_slots_three_failures_97_saved_no_debt(self):
        m,s,rows=self.run_loop(bad=(3,41,87))
        self.assertEqual(m.saved,97);self.assertEqual(m.failed,3);self.assertEqual(m.dropped,0)
        self.assertEqual([float(r['scheduled_s']) for r in rows],list(range(100)))
        self.assertEqual([int(r['cycle']) for r in rows],list(range(1,101)))
        self.assertEqual(len(list(s.directory.glob('*.png'))),97)
        self.assertEqual(s.document['session']['state'],'completed_with_warnings')
        self.assertEqual(sum(r['status']=='ENCODE_ERROR' for r in rows),3)
        events=Path(s.logs['events'].full_path).read_text();self.assertIn('continued',events);self.assertIn('one image encode failed',events)
    def test_single_failure_next_original_slot(self):
        m,s,rows=self.run_loop(bad=(2,),n=5)
        self.assertEqual(m.saved,4);self.assertEqual(m.failed,1)
        self.assertEqual([float(r['scheduled_s']) for r in rows],[0,1,2,3,4])
        self.assertEqual(rows[1]['filename'],'');self.assertEqual(rows[2]['status'],'OK')
        self.assertEqual(rows[1]['number'],rows[2]['number']) # success numbering retained; cycle is authoritative
    def test_slow_failed_capture_skips_elapsed_slots(self):
        m,s,rows=self.run_loop(bad=(2,),n=7,slow=True)
        self.assertEqual([float(r['scheduled_s']) for r in rows],[0,1,4,5,6])
        self.assertEqual(m.dropped,2);self.assertEqual(m.failed,1)
        self.assertIn('failed_capture_overrun',Path(s.logs['events'].full_path).read_text())
    def test_hard_output_failure_remains_failed(self):
        m,s,_=self.run_loop(bad=(2,),n=7,hard=True)
        self.assertIsInstance(m,OSError);self.assertEqual(s.document['session']['state'],'failed')
    def test_temporary_acquisition_recovers_warning(self):
        m,s,rows=self.run_loop(bad=(),n=6,acquisition=True)
        self.assertEqual(m.stopped,'duration');self.assertEqual(m.failed,1)
        self.assertGreater(m.saved,2);self.assertEqual(s.document['session']['state'],'completed_with_warnings')
        self.assertIn('camera_recovered',Path(s.logs['events'].full_path).read_text())
    def test_preview_fault_measurements_continue(self):
        m,s,rows=self.run_loop(bad=(),n=4,preview=True)
        self.assertEqual(m.saved,4);self.assertEqual(m.failed,0);self.assertEqual(s.document['session']['state'],'completed')
    def test_one_write_failure_next_image_succeeds(self):
        m,s,rows=self.run_loop(bad=(2,),n=5,write=True)
        self.assertEqual(m.saved,4);self.assertEqual(m.failed_writes,1)
        self.assertEqual(rows[1]['status'],'SAVE_ERROR');self.assertEqual(rows[2]['status'],'OK')
        self.assertEqual(s.document['session']['state'],'completed_with_warnings')
    def test_unrecoverable_camera_still_hard(self):
        m,s,rows=self.run_loop(bad=(),n=6,acquisition=True,unrecoverable=True)
        self.assertEqual(m.stopped,'camera_failures');self.assertEqual(s.document['session']['state'],'failed')
        self.assertEqual(m.saved,2)
    def test_status_exposes_missed_and_warning(self):
        from tlcam.live import LiveControl
        m,s,rows=self.run_loop(bad=(2,),n=5)
        live=LiveControl(m,s,None,Preview(False,2),s.document['settings'],SessionClock(counter=lambda:0))
        text=live.display_summary()
        self.assertIn('missed: 1',text);self.assertIn('session: WARNING',text)
    def test_capture_overrun_warning_no_compressed_grid(self):
        from tlcam.scheduler import Scheduler
        m=Scheduler(1,mode='strict');m.begin(0);m.finish(2.5,saved=False);m.finalize_wait(2.5)
        self.assertEqual(m.next_capture,3);self.assertEqual(m.failed,1);self.assertEqual(m.dropped,2)
    def test_shared_preview_view_error_isolated(self):
        p=Preview(True,2);messages=[];p.report=messages.append
        with patch.object(p,'_view',side_effect=ValueError('view error')):
            p.show_raw(np.zeros((12,16,3),np.uint8),0,{'camera':{'settings':{}},'roi':None})
        self.assertFalse(p.enabled);self.assertIn('capture continues',messages[0])

class ProgramTests(unittest.TestCase):
    run_loop=phase.MainLoopTests.run_loop
    def test_one_image_error_program_continues(self):
        save=rt.SessionStorage.save_image;calls=0
        def fail_once(store, number, pixels, *metadata):
            nonlocal calls
            calls+=1
            if calls==2:raise ValueError('local image encoding failed')
            return save(store, number, pixels, *metadata)
        with patch.object(rt.SessionStorage,'save_image',fail_once):
            m,s,rows,c=self.run_loop(phase.plan([phase.phase(interval=1,when={'after_s':4})]))
        self.assertEqual(s.document['session']['camera_program']['state'],'COMPLETED')
        self.assertEqual(s.document['session']['state'],'completed_with_warnings')
        self.assertEqual(m.failed,1);self.assertGreater(m.saved,1)
        self.assertEqual([float(r['scheduled_s']) for r in rows],[0,1,2,3])
        self.assertTrue(any(r['status']=='OK' and float(r['scheduled_s'])>1 for r in rows))
