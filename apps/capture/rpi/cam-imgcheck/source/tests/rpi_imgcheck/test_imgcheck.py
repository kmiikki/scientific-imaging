"""Hardware-free v0.1 acceptance, including the real still verifier with a fake driver."""
import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cv2
import numpy as np

ROOT=Path(__file__).resolve().parents[2]
RPI=ROOT/'apps/capture/rpi'
sys.path.insert(0,str(RPI))


def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


app=load('imgcheck_entry',RPI/'cam-imgcheck.py')
old=load('still_fixture',ROOT/'tests/rpi_camera/test_camera.py')
from imgcheck import VERSION
from imgcheck.gui import ViewMap, control, render, run_gui
from imgcheck.regions import Regions, manual_region
from imgcheck.review import analyze, image_stem
from camera_shared import roi_common


class PatternRequest(old.FakeRequest):
    def make_array(self, stream):
        frame=super().make_array(stream)
        if stream=='main':
            height,width=frame.shape[:2]
            y,x=np.indices((height,width))
            frame[:,:,0]=x
            frame[:,:,1]=y
            frame[:,:,2]=(x+y+self.metadata['TestPixel'])%256
        return frame


class Tests(unittest.TestCase):
    def setUp(self):
        self.stack=contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.base=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.cwd=self.base/'p'/'c'
        self.cwd.mkdir(parents=True)
        self.stack.enter_context(contextlib.chdir(self.cwd))
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        enums=SimpleNamespace(Manual=0,Auto=1,Continuous=2)
        controls=SimpleNamespace(AfModeEnum=enums,AfStateEnum=old.LC.controls.AfStateEnum,
                                 AfTriggerEnum=old.LC.controls.AfTriggerEnum,
                                 AfMeteringEnum=SimpleNamespace(Auto=0,Windows=1))
        self.stack.enter_context(patch.dict(sys.modules,libcamera=SimpleNamespace(controls=controls)))
        self.stack.enter_context(patch.object(old,'FakeRequest',PatternRequest))
        self.data=roi_common.create_roi(128,96,101,75,27,21,arbitrary_dimensions=True,adjustment='none')

    def write_json(self, directory=None, data=None):
        path=(directory or self.cwd)/'roi.json'
        path.write_text(json.dumps(self.data if data is None else data),encoding='utf8')
        return path

    def session(self, callback, *extra, af=False, fake=None):
        fake=fake or old.FakeCamera(af=af)
        args=app.arguments(['--camera-id','camera-B' if af else 'camera-A',
                            '--output-dir',str(self.cwd/'output'),*extra])
        app.run(args,cameras=old.CAMERAS,factory=lambda n:fake,gui=callback)
        self.assertTrue(fake.closed)
        return fake

    def test_c_p_gp_priority_and_file_unchanged(self):
        for directory in (self.base,self.cwd.parent,self.cwd):
            path=self.write_json(directory)
            before=path.read_bytes()
            r=Regions((128,96))
            self.assertEqual(Path(r.json.path),path)
            self.assertEqual(r.active.xywh,(101,75,27,21))
            self.assertFalse(r.json.relative)
            self.assertEqual(path.read_bytes(),before)

    def test_nearest_invalid_or_mismatched_is_fatal(self):
        self.write_json(self.base)
        for bad in ({'schema_version':'0.9'}, {'schema_version':'1.0'},
                    roi_common.create_roi(64,48,2,2,8,8)):
            path=self.write_json(self.cwd,bad)
            with self.assertRaisesRegex(ValueError,'roi.json'):
                Regions((128,96))
            path.write_text('bad json')
            with self.assertRaisesRegex(ValueError,'roi.json'):
                Regions((128,96))

    def test_missing_legacy_ignored_and_explicit_roi_refused(self):
        (self.cwd/'roi.ini').write_text('roi=0,0,1,1')
        regions=Regions((128,96))
        self.assertEqual(regions.active.source,'fov')
        with self.assertRaises(ValueError):
            regions.capture_area('roi')
        with self.assertRaises(ValueError):
            Regions((128,96),file=self.cwd/'roi.ini')
        regions.draw((5,5,13,9))
        self.assertEqual(regions.capture_area('roi').xywh,(5,5,13,9))

    def test_relative_opt_in_no_growth_or_clamp(self):
        self.write_json()
        with self.assertRaises(ValueError):
            Regions((256,192))
        self.assertEqual(Regions((256,192),relative=True).json.xywh,(202,150,54,42))
        with self.assertRaises(ValueError):
            Regions((200,192),relative=True)
        self.write_json(data=roi_common.create_roi(128,96,127,95,1,1,arbitrary_dimensions=True,adjustment='none'))
        with self.assertRaises(ValueError):
            Regions((32,24),relative=True)

    def test_sidecar_rejects_other_camera_and_fov(self):
        self.write_json()
        side={'image':self.data['image'],'capture':{'camera':{'id':'a'},'frame_metadata':{'ScalerCrop':[4,4,128,96]}}}
        (self.cwd/'roi-camera-metadata.json').write_text(json.dumps(side))
        for identity,rect in [('b',(4,4,128,96)),('a',(0,0,128,96))]:
            with self.assertRaises(ValueError):
                Regions((128,96),camera_id=identity,camera_crop=rect)
        self.assertIsNotNone(Regions((128,96),camera_id='a',camera_crop=(4,4,128,96)).json)

    def test_camera_selection_and_modes(self):
        for flags in ([], ['-i']):
            with self.assertRaisesRegex(ValueError, 'non-interactive'):
                app.select_camera(old.CAMERAS, app.arguments(flags), lambda _: self.fail('unexpected prompt'))
        with patch.object(sys.stdin, 'isatty', return_value=True), patch.object(sys.stdout, 'isatty', return_value=True):
            for flags in ([], ['-i']):
                replies = iter(('9', '2'))
                self.assertEqual(app.select_camera(old.CAMERAS, app.arguments(flags), lambda _: next(replies))['num'], 3)
            self.assertEqual(app.select_camera(old.CAMERAS[:1], app.arguments([]),
                                               lambda _: self.fail('unexpected prompt'))['num'], 7)
        self.assertEqual(app.select_camera(old.CAMERAS[::-1],app.arguments(['--camera','7']))['id'],'camera-A')
        with self.assertRaises(ValueError):
            app.select_camera(old.CAMERAS,app.arguments(['--camera-id','missing']))
        fake=old.FakeCamera()
        app.run(app.arguments(['--list-cameras']),cameras=old.CAMERAS,factory=lambda _:self.fail())
        app.run(app.arguments(['--camera','7','--list-modes']),cameras=old.CAMERAS,factory=lambda _:fake)
        self.assertTrue(fake.closed)
        self.assertFalse(fake.started)
        self.session(lambda s:self.assertEqual(s.regions.size,(64,48)),'--sensor-mode','0')

    def test_usb_filtered_before_listing_and_opening(self):
        from rpi_still.rpi_still_deps import roi_camera as rc
        c920 = {'Num': 1, 'Id': '/base/axi/pcie@1000120000/rp1/usb@300000-1:1.0-046d:082d',
                'Model': 'HD Pro Webcam C920', 'Location': 2}
        elp = {'Num': 0, 'Id': '/sys/devices/platform/usb2/2-1:1.0-32e4:5234',
               'Model': 'USB Camera', 'Location': 2}
        csi = {'Num': 4, 'Id': '/base/axi/i2c@88000/imx708@1a', 'Model': 'imx708', 'Location': 2}
        available = [elp, c920, csi]
        cls = SimpleNamespace(global_camera_info=lambda: available)
        with patch.object(rc.camera_rpi, '_picamera2_class', return_value=cls):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                app.run(app.arguments(['--list-cameras']), factory=lambda _: self.fail('opened during listing'))
            self.assertIn('index=4 model=imx708', out.getvalue())
            self.assertNotIn('C920', out.getvalue())
            self.assertNotIn('32e4', out.getvalue())
            fake = old.FakeCamera()
            opened = []
            app.run(app.arguments(['--list-modes']), factory=lambda index: opened.append(index) or fake)
            self.assertEqual(opened, [4])
            for selector in (['--camera', '1'], ['--camera-id', elp['Id']]):
                with self.assertRaisesRegex(ValueError, 'USB/UVC camera'):
                    app.run(app.arguments([*selector, '--list-modes']), factory=lambda _: self.fail('opened USB'))
            available.pop()
            for flags in (['--list-cameras'], ['--list-modes']):
                with self.assertRaisesRegex((ValueError, RuntimeError), '(?i)no supported CSI camera'):
                    app.run(app.arguments(flags), factory=lambda _: self.fail('opened USB'))

    def test_fast_preview_cadence_geometry_and_settled_main(self):
        from imgcheck import review
        from imgcheck.regions import stream_rect
        fake = old.FakeCamera()
        def check(s):
            before = len(fake.requests)
            verify = s.cap.last_verification
            timestamp = s.cap.last_timestamp
            # Use a smaller actual stream in the synthetic tests.
            s.cap.preview_resolution = (64, 48)
            fake.config['lores']['size'] = (64, 48)
            clock = [0]
            s.regions.draw((13, 17, 27, 29))
            with patch.object(review, 'perf_counter_ns', side_effect=lambda: clock[0]):
                a = s.fast_preview()
                clock[0] = 50_000_000
                b = s.fast_preview()
                clock[0] = 200_000_000
                c = s.fast_preview()
                s.regions.draw((17, 21, 21, 24))
                d = s.fast_preview()
            self.assertIs(a.metrics, b.metrics)
            self.assertIsNot(b.metrics, c.metrics)
            self.assertIsNot(c.metrics, d.metrics)
            self.assertEqual([shot.timing['histogram_updated'] for shot in (a,b,c,d)], [True,False,True,True])
            self.assertEqual((len(fake.requests)-before, b.image.shape), (4, (48,64,3)))
            self.assertFalse(a.image.flags.writeable)
            self.assertEqual(stream_rect(a.region.xywh, a.region.size, a.image.shape), (6,8,14,15))
            self.assertEqual(a.metrics['pixels'], 14*15)
            _, mapping = render(a, a.region, True, False, a.metrics, '', s.args, mode='LIVE')
            self.assertEqual(mapping.xywh, (13,17,27,29))
            self.assertEqual(mapping.rotation, 90)
            self.assertEqual(mapping.drag((0,0), (mapping.width-1,mapping.height-1)), a.region.xywh)
            self.assertIs(verify, s.cap.last_verification)
            self.assertEqual(timestamp, s.cap.last_timestamp)
            self.assertTrue(all(req.released for req in fake.requests))
            with self.assertRaisesRegex(ValueError, 'verified main reference'):
                s.take(a)
            self.assertEqual(len(fake.requests), before+4)
            for acquire in (s.preview, s.take):
                start = len(fake.requests)
                main = acquire()
                self.assertEqual(main.camera_record['pixel_source'], 'main')
                self.assertEqual(main.image.shape, (96,128,3))
                self.assertGreaterEqual(len(fake.requests)-start, 6)
                checks = main.camera_record['verification']['checks']
                self.assertTrue(next(c['passed'] for c in checks if c['name']=='ExposureStartAfterControls'))
                self.assertEqual(main.camera_record['verification']['consecutive_matches'], 3)
        self.session(check, '--preview-mode', 'fast', '--rotate', '90', fake=fake)

    def test_fast_request_released_when_array_copy_fails(self):
        def check(s):
            fake = s.cap.picam.real
            with patch.object(PatternRequest, 'make_array', side_effect=ValueError('broken lores')):
                with self.assertRaisesRegex(ValueError, 'broken lores'):
                    s.fast_preview()
            self.assertTrue(fake.requests[-1].released)
            fake.wait_error = True
            with self.assertRaises(TimeoutError):
                s.fast_preview()
            fake.cancel_all_and_flush.assert_called_once()
            fake.wait_error = False
        self.session(check, '--preview-mode', 'fast')

    def test_fast_gui_waits_for_displayed_main_approval(self):
        import imgcheck.gui as ui
        def check(s):
            displayed = [None]
            phase = iter((('LIVE','lores','x'), ('LIVE','main','x'), ('LIVE','lores','s'),
                          ('REFERENCE','main',''), ('REFERENCE','main',' ')))
            step = next(phase)
            deadline = time.monotonic()+5
            def observe(shot, *params, **kwargs):
                displayed[0] = (kwargs['mode'], shot.camera_record.get('pixel_source'))
                return render(shot, *params, **kwargs)
            def key(_):
                nonlocal step
                time.sleep(.002)
                self.assertLess(time.monotonic(), deadline, str(displayed[0]))
                if step and displayed[0] == step[:2]:
                    self.assertIsNone(s.last)
                    pressed = step[2]
                    step = next(phase, None)
                    return ord(pressed) if pressed else -1
                if step is None and (s.args.output_dir/'img-0001.json').exists():
                    return ord('q')
                return -1
            with patch.object(ui,'render',side_effect=observe), patch.object(cv2,'namedWindow'), \
                    patch.object(cv2,'setMouseCallback'), patch.object(cv2,'imshow'), \
                    patch.object(cv2,'getWindowProperty',return_value=1), \
                    patch.object(cv2,'waitKeyEx',side_effect=key), patch.object(cv2,'destroyWindow'):
                ui.run_gui(s)
            metadata = json.loads((s.args.output_dir/'img-0001.json').read_text())
            self.assertEqual(metadata['camera']['wysiwyg']['reference_stream'], 'main')
            self.assertTrue((s.args.output_dir/'img-0001-reference.png').is_file())
            self.assertEqual(s.last.camera_record['pixel_source'], 'main')
        self.session(check, '--preview-mode','fast','--save-reference','--number','1','--no-datetime')

    def test_fast_gui_pause_saves_frozen_pixels_and_resumes(self):
        import imgcheck.gui as ui
        from imgcheck.regions import stream_rect

        def check(s):
            s.cap.preview_resolution = (64, 48)
            s.cap.picam.real.config['lores']['size'] = (64, 48)
            current = {}
            frozen = None
            paused_at = None
            stage = 0
            deadline = time.monotonic() + 5

            def observe(shot, *params, **kwargs):
                current.update(shot=shot, mode=kwargs['mode'])
                return render(shot, *params, **kwargs)

            def key(_):
                nonlocal stage, frozen, paused_at
                time.sleep(.002)
                self.assertLess(time.monotonic(), deadline)
                if not current:
                    return -1
                if stage == 0:
                    frozen = current['shot']
                    stage = 1
                    return ord('p')
                if stage == 1 and current['mode'] == 'PAUSED':
                    self.assertIs(current['shot'], frozen)
                    paused_at = len(s.cap.picam.real.requests)
                    stage = 2
                    return ord('?')
                if stage == 2 and s.args.show_keys:
                    self.assertIs(current['shot'], frozen)
                    stage = 3
                    return ord('s')
                if stage == 3 and s.number == 2:
                    self.assertLessEqual(len(s.cap.picam.real.requests), paused_at + 1)
                    self.assertIs(current['shot'], frozen)
                    self.assertIsNone(s.last)
                    stage = 4
                    return ord('p')
                if stage == 4 and current['mode'] == 'LIVE' and current['shot'] is not frozen:
                    return ord('q')
                return -1

            with patch.object(ui,'render',side_effect=observe), patch.object(cv2,'namedWindow'), \
                    patch.object(cv2,'setMouseCallback'), patch.object(cv2,'imshow'), \
                    patch.object(cv2,'getWindowProperty',return_value=1), \
                    patch.object(cv2,'waitKeyEx',side_effect=key), patch.object(cv2,'destroyWindow'):
                ui.run_gui(s)
            directory = s.args.output_dir
            meta = json.loads((directory/'img-0001.json').read_text())
            region = frozen.region
            x,y,w,h = stream_rect(region.xywh, region.size, frozen.image.shape)
            self.assertEqual(meta['saved_xywh'], [x,y,w,h])
            self.assertEqual(meta['saved_xywh_space'], 'preview lores')
            self.assertEqual(meta['camera']['frame_role'], 'paused')
            self.assertEqual(meta['sensor_timestamp_ns'], frozen.camera_record['frame_metadata']['SensorTimestamp'])
            np.testing.assert_array_equal(cv2.imread(str(directory/'img-0001.png')),
                                          np.rot90(frozen.image[y:y+h,x:x+w], -1))

        self.session(check,'--roi-px','10,20,50,40','--view','roi','--rotate','90',
                     '--number','1','--no-datetime')

    def test_controls_confirmed_fresh_and_cached(self):
        def check(s):
            shot=s.take()
            record=shot.camera_record
            self.assertEqual(record['frame_metadata']['ExposureTime'],30000)
            self.assertEqual(record['exposure']['actual_analogue_gain'],2.0)
            self.assertTrue(record['white_balance']['verified'])
            self.assertTrue(record['verification']['consecutive_matches']>=3)
            s.cap.set_exposure(55)
            n=len(s.cap.picam.real.requests)
            image,_=s.save()
            self.assertEqual(n,len(s.cap.picam.real.requests))
            meta=json.loads(image.with_suffix('.json').read_text())
            self.assertEqual(meta['camera']['frame_metadata']['ExposureTime'],30000)
            self.assertEqual(meta['host_received_at'],shot.received.isoformat(timespec='microseconds'))
            self.assertEqual(meta['sensor_timestamp_ns'],record['frame_metadata']['SensorTimestamp'])
            self.assertTrue(shot.received.strftime('%Y%m%d-%H%M%S-%f') in image.name)
        fake=self.session(check,'--shutter','30000','--ag','2','--colour-gains','1.2,1.8')
        self.assertTrue(all(r.released for r in fake.requests))

    def test_shutter_limit_and_auto(self):
        def check(s):
            control(s.cap,'+')
            self.assertEqual(s.cap.manual_us,1_000_000)
            control(s.cap,'-')
            self.assertLess(s.cap.manual_us,1_000_000)
            control(s.cap,'0')
            self.assertIsNone(s.cap.manual_us)
        self.session(check,'--shutter','1000000')
        for args in (['--shutter','1000001'],['--no-datetime'],['--awbgains','nan,1']):
            with self.assertRaises(SystemExit):
                app.arguments(args)

    def test_fov_roi_view_and_captured_pixels_both_sources(self):
        self.write_json()
        def check(s):
            first=s.take()
            for zoom in (False,True):
                canvas,mapping=render(first,s.regions.active,zoom,True,first.metrics,'',s.args)
                self.assertFalse(np.shares_memory(canvas,first.image))
                self.assertEqual(mapping.xywh,first.region.xywh if zoom else (0,0,128,96))
            s.regions.toggle()
            n=len(s.cap.picam.real.requests)
            path,_=s.save()
            self.assertEqual(n,len(s.cap.picam.real.requests))
            np.testing.assert_array_equal(cv2.imread(str(path)),first.image[7:26,9:30])
            self.assertEqual(json.loads(path.with_suffix('.json').read_text())['roi']['source'],'manual')
            second=s.take()
            path,_=s.save()
            np.testing.assert_array_equal(cv2.imread(str(path)),second.image[75:96,101:128])
            self.assertEqual(second.metrics['pixels'],27*21)
            self.assertEqual(second.metrics['sharpness'],float(cv2.Laplacian(
                cv2.cvtColor(second.image[75:96,101:128],cv2.COLOR_BGR2GRAY),cv2.CV_64F,ksize=3).var()))
            self.assertEqual(json.loads(path.with_suffix('.json').read_text())['roi']['source'],'json')
        self.session(check,'--roi-px','9,7,21,19','--capture','roi','--number','9999','--digits','4')
        self.assertTrue(any('10000.png' in p.name for p in (self.cwd/'output').iterdir()))

    def test_mouse_drag_in_zoom_and_margins(self):
        r=Regions((128,96),manual=(10,9,40,30))
        initial=Regions((128,96),manual=(10,9,40,30),source='fov')
        initial.draw((2,3,6,7))
        initial.reset()
        self.assertEqual(initial.active.source,'fov')
        m=ViewMap(r.active.xywh,80,60)
        self.assertIsNone(m.drag((1,0),(80,59)))
        r.draw(m.drag((79,59),(40,30)))
        self.assertEqual(r.manual.xywh,(30,24,20,15))
        r.reset()
        self.assertEqual(r.active.xywh,(10,9,40,30))

    def test_gui_events_mouse_view_and_delayed_save(self):
        self.write_json()
        callbacks={}
        def gui(s):
            from imgcheck import gui as ui
            phases=iter(('drag','release','v','h','u','s','wait-save','u',' ','wait-review','s','wait-new','o','q'))
            phase=next(phases)
            deadline=time.monotonic()+8
            def key(delay):
                nonlocal phase
                if time.monotonic()>deadline:
                    self.fail('GUI test stalled at '+phase)
                time.sleep(.005)
                if not s.last or s.last.timing.get('display_ns') is None:
                    return -1
                if phase=='wait-save' and s.number!=2 or phase=='wait-new' and s.number!=3:
                    return -1
                if phase=='wait-review' and s.last.camera_record['frame_metadata']['SensorTimestamp'] == first_stamp[0]:
                    return -1
                item=phase
                if item==' ':
                    first_stamp[0]=s.last.camera_record['frame_metadata']['SensorTimestamp']
                phase=next(phases,None)
                if item=='drag':
                    cb=callbacks['mouse']
                    cb(cv2.EVENT_LBUTTONDOWN,5,7,0,None)
                    cb(cv2.EVENT_MOUSEMOVE,13,17,cv2.EVENT_FLAG_LBUTTON,None)
                    return -1
                if item=='release':
                    self.assertEqual(s.regions.active.source, 'json')
                    self.assertEqual(analyze_drag.call_count, 0)
                    self.assertTrue(np.array_equal(callbacks['canvas'][17,13], (40,220,255)))
                    cb=callbacks['mouse']
                    cb(cv2.EVENT_LBUTTONUP,13,17,0,None)
                    return -1
                return ord(item) if len(item)==1 else -1
            first_stamp=[None]
            with patch.object(cv2,'namedWindow'), patch.object(cv2,'setMouseCallback',
                    side_effect=lambda title,cb:callbacks.update(mouse=cb)), patch.object(
                    cv2,'imshow',side_effect=lambda _,canvas:callbacks.update(canvas=canvas)), \
                    patch.object(cv2,'waitKeyEx',side_effect=key), patch.object(cv2,'getWindowProperty',return_value=1), \
                    patch.object(cv2,'destroyWindow') as closed, patch.object(
                        ui,'analyze_patch',wraps=ui.analyze_patch) as analyze_drag:
                run_gui(s)
            closed.assert_called_once()
            self.assertGreater(analyze_drag.call_count, 0)
        self.session(gui,'--no-live','--display-width','128','--display-height','96','--number','1','--no-datetime')
        out=self.cwd/'output'
        first=json.loads((out/'img-0001.json').read_text())
        second=json.loads((out/'img-0002.json').read_text())
        self.assertEqual(first['roi']['source'],'json')
        self.assertEqual(second['roi']['source'],'manual')
        self.assertEqual(second['saved_xywh'],[5,7,9,11])
        self.assertGreater(second['sensor_timestamp_ns'],first['sensor_timestamp_ns'])
        self.assertGreater(second['timing_ns']['display_ns'],0)

    def test_per_camera_config_and_cli_overrides(self):
        from rpi_still.rpi_still_deps import common
        data=common.create_config('rpi',cameras={'test-hq':{'exposure':{'auto':False,'exposure_ms':25,'analogue_gain':2},
             'white_balance':{'auto':False,'rgain':1.3,'bgain':1.7}}})
        (self.cwd/'rpicam.json').write_text(json.dumps(data))
        def manual(s):
            shot=s.take()
            self.assertEqual(shot.camera_record['exposure']['requested_us'],25000)
            p, _ = s.save(shot)
            record = json.loads(p.with_suffix('.json').read_text())
            self.assertEqual(len(record['camera']['config_sources']), 1)
            self.assertNotIn(str(self.cwd), json.dumps(record))
        self.session(manual)
        def automatic(s):
            self.assertIsNone(s.cap.manual_us)
            self.assertIsNone(s.cap.wb_gains)
        self.session(automatic,'--ae','--awb')
        self.session(automatic,af=True)

    def test_installed_launcher_from_foreign_working_directory(self):
        installer=load('installer',ROOT/'scripts/install-cam-imgcheck.py')
        prefix=self.base/'stage'
        entry=installer.install(prefix)
        self.assertEqual(entry,installer.install(prefix))
        code="""import sys,types,runpy
sys.modules['picamera2']=types.SimpleNamespace(Picamera2=types.SimpleNamespace(global_camera_info=lambda:[
    {'Num':4,'Model':'imx708','Id':'camera-from-installed-copy'}]))
sys.argv=[sys.argv[1],'--list-cameras']
runpy.run_path(sys.argv[0],run_name='__main__')
from pathlib import Path
from camera_shared import camera_preview
assert Path(camera_preview.__file__).is_relative_to(Path(sys.argv[0]).resolve().parents[1])
assert camera_preview.shortcut_panel(320, (('', (('P', 'Pause'),)),)).any()
"""
        env=os.environ.copy()
        env.pop('PYTHONPATH',None)
        env.pop('PYTHONDONTWRITEBYTECODE', None)
        p=subprocess.run([sys.executable,'-I','-c',code,str(entry)],cwd=self.cwd,env=env,
                         text=True,capture_output=True,timeout=30)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertIn('camera-from-installed-copy',p.stdout)
        self.assertFalse(list(prefix.rglob('__pycache__')))

    def test_hardware_protocol_with_fake_driver(self):
        from rpi_still.rpi_still_deps import roi_camera as rc
        driver=load('protocol',ROOT/'tests/rpi_imgcheck/hardware_acceptance.py')
        for index,model in enumerate(('imx477','imx708')):
            identity=dict(old.CAMERAS[index],model=model)
            def factory(_):
                f=old.FakeCamera(af=index==1)
                f.sensor_modes=[dict(size=(1280,720),bit_depth=10,fps=30)]
                if index==1:
                    f.camera_controls['AnalogueGain']=(1.122807,8.,2.)
                return f
            out=self.base/model
            with patch.object(rc.camera_rpi,'discover_cameras',return_value=[identity]), \
                    patch.object(rc,'_picamera_factory',side_effect=factory):
                code=driver.run(SimpleNamespace(camera=identity['num'],model=model,out=out,sensor_mode=0,repeat=1,rotate=90*index))
            rows=json.loads((out/'results.json').read_text())
            self.assertEqual(code,0,[(row['case'],row.get('error',row.get('detail'))) for row in rows if row['result']!='pass'])
            self.assertEqual(len(rows),13 if index==0 else 16)

    def test_gray_rgb_numeric_levels_are_native_and_immutable(self):
        from imgcheck.gui import histogram
        frame=np.array([[[10,20,220],[60,60,60],[0,0,0],[255,255,255]]],np.uint8)
        gray=cv2.cvtColor(frame,cv2.COLOR_BGR2GRAY)
        m=analyze(frame,manual_region((4,1),(0,0,4,1)),10,220)
        for key,values in zip(('R','G','B','GRAY'),(*cv2.split(frame)[::-1],gray)):
            info=m['channel_levels'][key]
            self.assertEqual(info['mean'],np.mean(values))
            self.assertEqual(info['median'],np.median(values))
            self.assertEqual(info['clipped_percent'],100*np.mean((values<=10)|(values>=220)))
        import copy
        original=copy.deepcopy(m)
        screen=np.full((300,500,3),180,np.uint8)
        def panel(alpha,background='overlay',position='bottom-right',mode='RGB+GRAY'):
            image=screen.copy()
            histogram(image,m,mode,background,alpha,position)
            return image
        bare,default,solid=panel(0),panel(35),panel(100)
        # All non-background pixels of the zero-opacity panel are curve/text pixels.
        strokes=np.any(bare!=screen,axis=2)
        self.assertTrue(strokes.any())
        np.testing.assert_array_equal(bare[strokes],solid[strokes])
        np.testing.assert_array_equal(default[:180],screen[:180])
        np.testing.assert_array_equal(solid,panel(0,'opaque'))
        at=(250,400)
        np.testing.assert_array_equal(solid[at],[24,19,14])
        np.testing.assert_allclose(default[at],.65*180+.35*np.array([24,19,14]),atol=1)
        for corner in ('top-left','bottom-left','top-right'):
            self.assertFalse(np.array_equal(default,panel(35,position=corner)))
        self.assertFalse(np.array_equal(panel(35,mode='RGB'),panel(35,mode='GRAY')))
        self.assertEqual(m,original)

    def test_preview_comparison_and_manual_control_readbacks(self):
        from imgcheck.gui import tune
        from imgcheck.photometry import compare
        def check(s):
            paired=[]
            a=s.preview(companion=paired.append)
            self.assertIsNone(s.last)
            self.assertEqual(len(paired),1)
            self.assertEqual(a.camera_record['pixel_source'],'main')
            b=s.take(a)
            ref=b.camera_record['wysiwyg']
            self.assertEqual(ref['reference_metadata']['SensorTimestamp'],a.camera_record['frame_metadata']['SensorTimestamp'])
            self.assertEqual(ref['reference_role'],'live')
            same=compare(a.image,a.image)
            self.assertEqual(same['result'],'within limits')
            diff=compare(np.zeros((8,8,3),np.uint8),np.full((8,8,3),18,np.uint8))
            self.assertIn('mean_y_dn',diff['failed'])
            self.assertEqual(diff['signed_y_delta_bins_minus255_to255'][255+18],64)
            locked=tune(s,'k',a,None)
            self.assertFalse(s.cap.picam.real.controls['AeEnable'])
            self.assertFalse(s.cap.picam.real.controls['AwbEnable'])
            for key in ('2','1','wb-lock','w','0','+','f','c','m','[',']'):
                locked=tune(s,key,locked,None)
                self.assertEqual(locked.camera_record['frame_role'],'live')
            self.assertIs(s.last,b)
            path,_=s.save()
            record=json.loads(path.with_suffix('.json').read_text())
            np.testing.assert_array_equal(cv2.imread(str(path.parent/record['reference_png'])),a.image)
            self.assertEqual(b.camera_record['aperture']['user_f_number'],4)
            self.assertIsNone(b.camera_record['aperture']['reported_aperture'])
            s.cap.picam.real.metadata_override.update(AeEnable=True)
            with self.assertRaisesRegex(ValueError,'conflicts'):
                s.take()
            self.assertIs(s.last,b)
        self.session(check,'--aperture','4','--save-reference',af=True)

    def test_sensor_timing_does_not_decide_photometric_result(self):
        from dataclasses import replace
        from imgcheck.review import sensor_delta_ns
        for bad in (None, False, True, 0, -1, '123', float('nan'), 2.5):
            with self.subTest(stamp=bad):
                self.assertIsNone(sensor_delta_ns(bad, 9))
                self.assertIsNone(sensor_delta_ns(1, bad))
        self.assertIsNone(sensor_delta_ns(9, 9))
        self.assertIsNone(sensor_delta_ns(9, 8))

        def check(session):
            reference = session.preview()
            still = session.take()
            ref_stamp = reference.camera_record['frame_metadata']['SensorTimestamp']
            # Both frames have the same host receipt time; sensor times drive the gap.
            reference = replace(reference, received=still.received)
            for level, gap, verdict in ((255, 1, 'deviation'), (0, 8_000_000_000, 'within limits')):
                pixels = reference.image.copy()
                if level:
                    pixels.fill(level)
                still.camera_record['frame_metadata']['SensorTimestamp'] = ref_stamp + gap
                with patch.object(session, '_acquire', return_value=replace(still, image=pixels)):
                    result = session.take(reference).camera_record['wysiwyg']
                self.assertEqual(result['result'], verdict)
                self.assertEqual(result['sensor_delta_ns'], gap)
            del reference.camera_record['frame_metadata']['SensorTimestamp']
            with patch.object(session, '_acquire', return_value=replace(still, image=reference.image)):
                result = session.take(reference).camera_record['wysiwyg']
            self.assertIsNone(result['sensor_delta_ns'])
            self.assertEqual(result['result'], 'within limits')
        self.session(check)

    def test_out_of_range_ag_and_protocol_ag2(self):
        fake=old.FakeCamera()
        fake.camera_controls['AnalogueGain']=(1.122807,8.,2.)
        with self.assertRaisesRegex(RuntimeError,'AnalogueGain.*outside'):
            self.session(lambda s:None,'--ag','1',fake=fake)
        self.assertTrue(fake.closed)
        self.session(lambda s:self.assertEqual(s.take().camera_record['exposure']['actual_analogue_gain'],2),
                     '--ag','2','--shutter','10000')

    def test_live_review_gui_priority_new_save_and_histogram_settings(self):
        import threading
        import imgcheck.gui as ui
        from collections import deque
        def check(s):
            counts={'preview':0,'take':0}
            snapshots=[]
            refs=[]
            frames=[]
            counter=[0]
            maximum=[0]
            displayed=[None]
            cb={}
            orig_render=ui.render
            def render_frame(shot,r,zoom,hist,metrics,status,args,**kwargs):
                displayed[0]=shot
                frames.append((shot.camera_record['frame_role'],hist,args.hist_background,args.hist_opacity,args.hist_position))
                return orig_render(shot,r,zoom,hist,metrics,status,args,**kwargs)
            def slow(fn,name):
                def capture(*params):
                    counter[0]+=1
                    maximum[0]=max(maximum[0],counter[0])
                    try:
                        time.sleep(.035)
                        value=fn(*params)
                        counts[name]+=1
                        if name=='take':
                            refs.append(params[0] if params else None)
                        return value
                    finally:
                        counter[0]-=1
                return capture
            phases=deque(('d','8','y','h','j','drag','space','l','s','close'))
            deadline=time.monotonic()+10
            polls=0
            def wait(delay):
                nonlocal polls
                polls+=1
                time.sleep(.003)
                if time.monotonic()>deadline:
                    self.fail('stalled in '+str(list(phases)))
                if not phases or counts['preview']<2 or displayed[0] is None:
                    return -1
                item=phases[0]
                if item=='drag':
                    cb['mouse'](cv2.EVENT_LBUTTONDOWN,1,3,0,None)
                    cb['mouse'](cv2.EVENT_LBUTTONUP,17,19,0,None)
                elif item=='space':
                    if s.regions.active.source!='manual' or counter[0]==0:
                        return -1
                    snapshots.append(displayed[0])
                elif item=='l' and (not s.last or displayed[0] is not s.last):
                    return -1
                elif item=='s' and s.last and displayed[0] is s.last:
                    return -1
                elif item=='close':
                    if s.number!=2 or counter[0]==0:
                        return -1
                    cb['closing']=True
                phases.popleft()
                return ord(' ') if item=='space' else ord(item) if len(item)==1 else -1
            with patch.object(s,'preview',side_effect=slow(s.preview,'preview')), patch.object(
                s,'take',side_effect=slow(s.take,'take')),patch.object(ui,'render',side_effect=render_frame),patch.object(
                cv2,'namedWindow'),patch.object(cv2,'setMouseCallback',side_effect=lambda _,fn:cb.update(mouse=fn)),patch.object(
                cv2,'imshow'),patch.object(cv2,'waitKeyEx',side_effect=wait),patch.object(cv2,'getWindowProperty',
                side_effect=lambda *_:0 if cb.get('closing') else 1),patch.object(cv2,'destroyWindow'):
                ui.run_gui(s)
            self.assertEqual(maximum[0],1)
            self.assertGreater(polls,counts['preview']+counts['take'])
            self.assertEqual(counts['take'],2)
            self.assertEqual(s.number, 2)  # Only S wrote a file.
            saved = json.loads((self.cwd/'output/img-0001.json').read_text())
            self.assertEqual(saved['sensor_timestamp_ns'], s.last.camera_record['frame_metadata']['SensorTimestamp'])
            self.assertIs(refs[0],snapshots[0])
            self.assertTrue(any(v[0]=='still' for v in frames))
            self.assertTrue(any(v[1:] == ('RGB','opaque',40,'bottom-left') for v in frames))
            self.assertTrue(all(req.released for req in s.cap.picam.real.requests))
            self.assertGreaterEqual(s.preview_timing['discarded_completed'],1)
        self.session(check,'--preview-mode','verified','--number','1','--no-datetime','--display-width','128','--display-height','96')

    def test_wysiwyg_protocol_emits_reanalyzable_pairs_for_both_models(self):
        from rpi_still.rpi_still_deps import roi_camera as rc
        folder=ROOT/'tests/rpi_imgcheck'
        with patch.dict(sys.modules,hardware_acceptance=load('hw',folder/'hardware_acceptance.py')):
            protocol=load('wys',folder/'wysiwyg_acceptance.py')
        for index,model in enumerate(('imx477','imx708')):
            identity=dict(old.CAMERAS[index],model=model)
            def factory(_):
                f=old.FakeCamera(af=bool(index))
                f.sensor_modes=[dict(size=(1280,720),bit_depth=10,fps=30)]
                return f
            out=self.base/('wys-'+model)
            args=SimpleNamespace(out=out,model=model,camera=identity['num'],repeat=1,shutters=[10000],
                                 gains=[2.],sensor_mode=0,awbgains='1.2,1.8',lens_position=1.,display=False,rotate=270*index)
            with patch.object(rc.camera_rpi,'discover_cameras',return_value=[identity]),patch.object(
                    rc,'_picamera_factory',side_effect=factory):
                code=protocol.run(args)
            row=json.loads((out/'results.json').read_text())[0]
            self.assertIn(row['outcome'],('within limits','deviation'))
            self.assertEqual(code,int(row['outcome']!='within limits'))
            self.assertFalse(row['reference_presented'])
            case=out/row['folder']
            for name in ('reference-main.png','same-request-lores.png',row['metadata']):
                self.assertTrue((case/name).is_file())
            pair=json.loads((case/'same-request.json').read_text())
            self.assertEqual(pair['sensor_timestamp_ns'],row['reference_sensor_ns'])
            self.assertLess(row['reference_sensor_ns'],row['still_sensor_ns'])
            meta=json.loads((case/row['metadata']).read_text())
            self.assertEqual(meta['version'],VERSION)
            gap = row['still_sensor_ns'] - row['reference_sensor_ns']
            self.assertEqual(row['sensor_delta_ns'], gap)
            self.assertEqual(meta['camera']['wysiwyg']['sensor_delta_ns'], gap)
            reference=cv2.imread(str(case/'reference-main.png'))
            bins=np.bincount(cv2.cvtColor(reference,cv2.COLOR_BGR2GRAY).ravel(),minlength=256)
            self.assertEqual(meta['camera']['wysiwyg']['reference']['y_histogram'],bins.tolist())

    def test_exact_control_editors_publish_only_verified_image_and_histograms(self):
        import imgcheck.gui as ui
        from collections import deque
        def check(s):
            latest={}
            prompts=[]
            settling=[]
            actions=deque([('e30000\r',lambda m:m.get('ExposureTime')==30000),
                           ('g3\r',lambda m:m.get('AnalogueGain')==3),
                           ('+',lambda m:m.get('ExposureTime')==round(30000*2**(1/3))),
                           ('2',lambda m:abs(m.get('AnalogueGain',0)-3*2**(1/3))<1e-6),
                           ('wr1.2,1.8\r',lambda m:np.allclose(m.get('ColourGains'),[1.2,1.8])),
                           ('wk',lambda m:s.cap.wb_state['verified'])])
            keys=deque()
            waiting=None
            token=None
            original_render=ui.render
            original_text=cv2.putText
            original_preview=s.preview
            def delayed_preview():
                time.sleep(.025)
                return original_preview()
            def record_text(canvas,text,*rest,**kwargs):
                if 'Settling ' in text or 'Waiting for verified control update' in text:
                    settling.append(text)
                if text == 'White balance':
                    prompts.append(text)
                return original_text(canvas,text,*rest,**kwargs)
            def record(shot,region,zoom,hist,metrics,*rest,**kwargs):
                latest.update(shot=shot)
                roi=shot.image
                expected=np.bincount(roi[:,:,2].ravel(),minlength=256)
                np.testing.assert_array_equal(expected,metrics['histogram']['R'])
                self.assertEqual(shot.camera_record['frame_metadata']['TestPixel']%256,int(roi[0,0,2]))
                return original_render(shot,region,zoom,hist,metrics,*rest,**kwargs)
            deadline=time.monotonic()+8
            def wait(_):
                nonlocal waiting,token
                time.sleep(.003)
                if time.monotonic()>deadline:
                    self.fail('Numeric editor stalled; remaining '+str(actions))
                shot=latest.get('shot')
                if shot is None:
                    return -1
                if keys:
                    return ord(keys.popleft())
                if waiting and (shot is token or not waiting(shot.camera_record['frame_metadata'])):
                    return -1
                if not actions:
                    return ord('q')
                seq,waiting=actions.popleft()
                token=shot
                keys.extend(seq)
                return ord(keys.popleft())
            with patch.object(s,'preview',side_effect=delayed_preview),patch.object(ui,'render',side_effect=record),patch.object(cv2,'putText',side_effect=record_text),patch.object(
                 cv2,'namedWindow'),patch.object(cv2,'setMouseCallback'),patch.object(cv2,'imshow'),patch.object(
                 cv2,'waitKeyEx',side_effect=wait),patch.object(cv2,'getWindowProperty',return_value=1),patch.object(cv2,'destroyWindow'):
                ui.run_gui(s)
            self.assertTrue(settling)
            self.assertTrue(any('White balance' in v for v in prompts))
            self.assertIsNone(s.last)
        self.session(check, '--preview-mode', 'verified')

    def test_shortcut_layout_measures_weight_and_caches_help_pixels(self):
        from imgcheck import gui
        from camera_shared import camera_preview as shortcuts
        compact = (('?', 'Help'), ('P', 'Pause'), ('S', 'Capture & save'), ('X', 'VERIFIED'))
        for width in (320, 480, 960):
            with self.subTest(width=width):
                runs = gui.command_rows(compact, width)
                self.assertEqual([run.text for _, spans in runs for run in spans if run.key],
                                 [key for key, _ in compact])
                column_width, columns = gui.help_columns(width)
                self.assertEqual([run.text for col in columns for style, spans in col if style == 'command'
                                  for run in spans if run.key],
                                 [key for _, group in gui.KEY_GUIDE for key, _ in group])
                for style, spans, limit in (
                    *((style, spans, width) for style, spans in runs),
                    *((style, spans, column_width) for col in columns for style, spans in col),
                ):
                    previous_right = gui.MARGIN
                    for run in spans:
                        if style in gui.COMMAND_STYLES:
                            if run.key and run.x > gui.MARGIN:
                                self.assertGreaterEqual(run.x-previous_right, shortcuts.SHORTCUT_GAP)
                            measure = gui.guide_width if style == 'command' else shortcuts.shortcut_width
                            extent = measure(run.text, run.key)
                            alpha, left, _ = shortcuts._shortcut_mask(run.text, run.key)
                            self.assertTrue(alpha.any())
                            self.assertLessEqual(left + alpha.shape[1], extent)
                        else:
                            extent = gui.text_width(run.text, style)
                        self.assertGreaterEqual(run.x, previous_right)
                        previous_right = run.x + extent
                        self.assertLessEqual(previous_right, limit - gui.MARGIN)
                self.assertTrue(all(not run.key for _, spans in runs for run in spans
                                    if run.text in {action for _, action in compact}))
        gui.help_panel.cache_clear()
        gui.static_panel.cache_clear()
        with patch.object(cv2, 'putText', wraps=cv2.putText) as draw:
            first = gui.help_panel(960, 500, 0)
            calls = draw.call_count
            self.assertGreater(calls, 0)
            self.assertTrue({'Space / Enter', 'Pause / resume'}.isdisjoint(
                call.args[1] for call in draw.call_args_list))
            self.assertIs(gui.help_panel(960, 500, 0), first)
            self.assertEqual(draw.call_count, calls)
            self.assertFalse(first.flags.writeable)
        self.assertEqual(shortcuts._shortcut_font(True).getname(), ('Inter', 'SemiBold'))
        self.assertEqual(shortcuts._shortcut_font(False).getname(), ('Inter', 'Regular'))
        self.assertEqual(shortcuts._shortcut_font(True).size, shortcuts._shortcut_font(False).size)
        row = np.full((shortcuts.SHORTCUT_ROW_HEIGHT, 320, 3), shortcuts.SHORTCUT_BG, np.uint8)
        pair, = shortcuts.shortcut_rows((('H', 'Hold'),), 320)
        shortcuts.draw_shortcut_row(row, pair)
        for start, end, ink in ((pair[0].x, pair[1].x, (232, 232, 232)),
                                (pair[1].x, 320, (184, 184, 184))):
            self.assertTrue(np.all(row[:, start:end] == ink, axis=2).any())

    def test_help_below_or_inside_image_at_supported_work_areas(self):
        from imgcheck import gui
        base, keys = gui.status_rows('LIVE', dict(model='imx477', num=1), 'fast', 30,
                                     'EXP 1000000 / 999999 us | AG 23.423 / 23.41 (requested / camera)', '')
        for display in ((1024, 768), (1280, 720), (1920, 1080), (2560, 1440), (3840, 2160)):
            viewport = (display[0] - 24, display[1] - 76)
            for size in ((4056, 3040), (4608, 2592), (3040, 4056), (2592, 4608)):
                with self.subTest(display=display, size=size):
                    layout = gui.window_layout(size, (960, 620), viewport, 'help', base, keys)
                    normal = gui.window_layout(size, (960, 620), viewport, '', base, keys)
                    width, height = layout.image
                    self.assertEqual(normal.image, layout.image)
                    self.assertLessEqual(abs(width - size[0] * height / size[1]), 1.5)
                    img = np.full((height, width, 3), 123, np.uint8)
                    canvas = gui.with_panels(img, layout, base, keys, [], 0)
                    untouched_height = height - layout.overlay_height
                    np.testing.assert_array_equal(canvas[:untouched_height, :width], img[:untouched_height])
                    self.assertEqual(canvas.shape[1], max(width, min(320, viewport[0])))
                    self.assertLessEqual(canvas.shape[0], viewport[1])
                    expected = layout.extra_height or layout.overlay_height
                    self.assertGreater(expected, 0)
                    if layout.overlay_height:
                        wrapped = gui.with_panels(img, layout, base, keys, [], -1)
                        self.assertEqual(canvas.shape, wrapped.shape)
                        self.assertFalse(np.array_equal(canvas, wrapped))
        rows = gui.compact_rows(base, 320)
        text = ' '.join(run.text for _, line in rows for run in line)
        self.assertIn('1000000 / 999999 us', text)
        self.assertIn('23.423 / 23.41', text)

    def test_qt_platform_uses_matching_plugins_and_preserves_override(self):
        from camera_shared import gui_platform
        bundle = self.cwd / 'cv2'
        platforms = bundle / 'qt/plugins/platforms'
        platforms.mkdir(parents=True)
        (platforms / 'libqxcb.so').touch()
        with (patch.object(gui_platform.sys, 'platform', 'linux'),
              patch.object(cv2, '__file__', str(bundle / '__init__.py')),
              patch.object(cv2, 'getBuildInformation', return_value='  GUI: QT5\n'),
              patch.dict(os.environ, {'DISPLAY': ':0', 'WAYLAND_DISPLAY': 'wayland-0'}, clear=True)):
            self.assertEqual(gui_platform.qt_platform(), 'xcb')
            os.environ.pop('QT_QPA_PLATFORM')
            (platforms / 'libqwayland-generic.so').touch()
            self.assertEqual(gui_platform.qt_platform(), 'wayland;xcb')
            os.environ['QT_QPA_PLATFORM'] = 'wayland-egl'
            self.assertEqual(gui_platform.qt_platform(), 'wayland-egl')
            os.environ.pop('QT_QPA_PLATFORM')
            os.environ.pop('DISPLAY')
            self.assertEqual(gui_platform.qt_platform(), 'wayland')

    def test_cli_defaults_aliases_limits_and_conflicts(self):
        defaults=app.arguments([])
        self.assertEqual((defaults.start_mode,defaults.hist_mode,defaults.hist_background,
                          defaults.hist_opacity,defaults.hist_position,defaults.ev_step),
                         ('live','RGB+GRAY','overlay',35,'bottom-right',1/3))
        self.assertFalse(defaults.no_live or defaults.once)
        self.assertEqual(defaults.preview_mode, 'fast')
        self.assertTrue(app.arguments(['--no-live']).no_live)
        self.assertTrue(app.arguments(['--start-mode','review']).no_live)
        self.assertEqual(app.arguments(['--colour-gains','1.2,2']).awbgains,(1.2,2.))
        for flags in (['--ae','--shutter','2000'],['--awb-lock','--awbgains','1,1'],
                      ['--lock-controls','--ae'],['--hist-mode','off','--histogram'],
                      ['--hist-opacity','101'],['--hist-opacity','-1'],['--ev-step','nan'],
                      ['--ev-step','0'],['--aperture','inf'],['--no-live','--start-mode','live'],
                      ['--once','--no-live'],['--once','--save-reference'],['--isp','Gain=2'],
                      ['--isp','Contrast=inf'],['--isp','Contrast=1','--isp','Contrast=2']):
            with self.subTest(flags=flags),self.assertRaises(SystemExit):
                app.arguments(flags)
        for value in ('0','35','100'):
            self.assertEqual(app.arguments(['--hist-opacity',value]).hist_opacity,int(value))

    def test_cli_headless_settings_match_capture_metadata(self):
        fake=old.FakeCamera()
        fake.camera_controls['Contrast']=(0.,2.,1.)
        fake.metadata_override['Contrast']=1.5
        with patch.object(cv2,'namedWindow',side_effect=AssertionError('headless opened GUI')):
            self.session(lambda _:self.fail(),'--once','--shutter','30000','--ag','2',
                '--awbgains','1.2,1.8','--isp','Contrast=1.5','--isp-select','Contrast',
                '--roi-px','3,5,17,19','--view','roi','--hist-mode','GRAY','--hide-histogram',
                '--hist-opacity','72','--hist-position','top-left','--hist-background','opaque',
                '--ev-step','0.5','--aperture','5.6',fake=fake)
        meta=json.loads(next((self.cwd/'output').glob('*.json')).read_text())
        record=meta['camera']
        self.assertEqual(record['isp_requested'],{'Contrast':1.5})
        self.assertEqual(record['frame_metadata']['Contrast'],1.5)
        self.assertEqual(record['exposure']['actual_us'],30000)
        self.assertEqual(record['exposure']['requested_analogue_gain'],2)
        self.assertEqual(record['presentation'],dict(start_mode='headless',view='roi',rotate=0,analysis='hide',hist_mode='GRAY',
            hist_visible=False,hist_background='opaque',hist_opacity=72,hist_position='top-left',
            display_size=[960,620],ev_step=.5,isp_selected='Contrast'))
        self.assertEqual(meta['saved_size'],[17,19])
        self.assertEqual(record['aperture']['user_f_number'],5.6)
        self.assertEqual(record['wysiwyg']['result'],'no displayed reference')
        for option in ('--awb-lock','--lock-controls'):
            self.session(lambda s:self.assertTrue(s.take().camera_record['white_balance']['verified']),option)
        for flag,value in (('--isp','Brightness=2'),('--isp-select','Brightness'),('--isp','Contrast=3')):
            fake=old.FakeCamera()
            fake.camera_controls['Contrast']=(0.,2.,1.)
            with self.assertRaises(ValueError):
                self.session(lambda _:self.fail(),flag,value,fake=fake)
            self.assertTrue(fake.closed)

    def test_long_exposure_has_no_preview_fps_cap_and_truncation_is_rejected(self):
        from imgcheck.gui import tune
        def check(s):
            ref=s.preview()
            self.assertEqual(ref.camera_record['frame_metadata']['ExposureTime'],1000000)
            self.assertIsNone(s.cap.target_fps)
            self.assertGreaterEqual(s.cap.picam.real.controls['FrameDurationLimits'][1],1000000)
            self.assertIsNone(s.last)
            s.take(ref)
            previous=s.last
            with self.assertRaisesRegex(ValueError,'outside mode limits'):
                tune(s,'+',ref,None)
            s.cap.picam.real.metadata_override['ExposureTime']=33333
            with self.assertRaises(RuntimeError):
                s.preview()
            self.assertIs(s.last,previous)
            self.assertTrue(all(req.released for req in s.cap.picam.real.requests))
        self.session(check,'--shutter','1000000','--ag','2')
        for key in ('FrameDurationLimits','ExposureTime'):
            fake=old.FakeCamera()
            fake.camera_controls[key]=(100,250000,20000)
            with self.assertRaisesRegex(RuntimeError,'ExposureTime.*outside'):
                self.session(lambda _:self.fail(),'--shutter','1000000',fake=fake)
            self.assertTrue(fake.closed)

    def test_rotation_cli_choices_and_defaults(self):
        defaults=app.arguments([])
        self.assertEqual((defaults.rotate,defaults.analysis,defaults.show_keys),(0,'hide',False))
        for angle in (0,90,180,270):
            opts=app.arguments(['--rotate',str(angle),'--analysis','show','--show-keys'])
            self.assertEqual((opts.rotate,opts.analysis,opts.show_keys),(angle,'show',True))
        for flags in (['--rotate','45'],['--rotate','360'],['--rotate','-90'],['--analysis','off']):
            with self.subTest(flags=flags),self.assertRaises(SystemExit):
                app.arguments(flags)

    def test_rotated_mouse_map_and_native_edges(self):
        # The oracle rotates a native coordinate grid independently of ViewMap.
        for x0,y0,w,h in ((0,0,128,96),(31,29,27,19)):
            yy,xx=np.indices((h,w))
            grid=np.dstack((xx+x0,yy+y0)).astype(np.float32)
            for angle in (0,90,180,270):
                for dw,dh in ((w,h),(w*2,h*2),(w//2,h//2)):
                    display=np.rot90(cv2.resize(grid,(dw,dh),interpolation=cv2.INTER_NEAREST),-angle//90)
                    oh,ow=display.shape[:2]
                    m=ViewMap((x0,y0,w,h),ow,oh,angle)
                    for i,j in ((0,0),(ow-1,oh-1),(ow//3,oh//2)):
                        self.assertEqual(m.point(i,j),tuple(display[j,i]))
                    self.assertEqual(m.drag((ow-1,oh-1),(0,0)),(x0,y0,w,h))
                    self.assertIsNone(m.drag((0,0),(ow,oh-1)))
                    if dw==w:
                        first,last=(2,3),(10,9)
                        patch=display[3:10,2:11]
                        low=patch.min(axis=(0,1))
                        size=patch.max(axis=(0,1))-low+1
                        self.assertEqual(m.drag(last,first),(*low,*size))

    def test_once_rotation_pixels_png_jpeg_and_native_metadata(self):
        from imgcheck.review import encode_image
        self.write_json()
        roi_file=self.cwd/'roi.json'
        original=roi_file.read_bytes()
        for fmt in ('png','jpg'):
            for angle in (0,90,180,270):
                prefix=f'angle-{fmt}-{angle}'
                with patch.object(cv2,'namedWindow',side_effect=AssertionError('headless opened GUI')):
                    fake = self.session(lambda _:self.fail(),'--once','--rotate',str(angle),'--format',fmt,
                                        '--prefix',prefix,'--no-datetime','--number','1','--capture','roi')
                path=self.cwd/'output'/(prefix+'-0001.'+fmt)
                meta=json.loads(path.with_suffix('.json').read_text())
                x,y,w,h=meta['saved_xywh']
                self.assertEqual((x,y,w,h),(101,75,27,21))
                yy,xx=np.indices((h,w))
                paired = next(request.metadata for request in fake.requests
                              if request.metadata['SensorTimestamp'] == meta['sensor_timestamp_ns'])
                self.assertNotIn('TestPixel', meta['camera']['frame_metadata'])
                native=np.dstack((xx+x,yy+y,(xx+x+yy+y+paired['TestPixel'])%256)).astype(np.uint8)
                expected=np.rot90(native,-angle//90)
                decoded=cv2.imread(str(path))
                self.assertEqual(meta['rotation_cw_degrees'],angle)
                self.assertEqual(meta['saved_size'],list(expected.shape[:2][::-1]))
                self.assertEqual(meta['saved_xywh_space'],'native main')
                if fmt=='png':
                    np.testing.assert_array_equal(decoded,expected)
                else:
                    gold=cv2.imdecode(np.frombuffer(encode_image(expected,'jpg',95,''),np.uint8),cv2.IMREAD_COLOR)
                    np.testing.assert_array_equal(decoded,gold)
                for k,plane in zip('RGB',cv2.split(native)[::-1]):
                    self.assertEqual(meta['analysis']['histogram'][k],np.bincount(plane.ravel(),minlength=256).tolist())
        self.assertEqual(roi_file.read_bytes(),original)

    def test_review_turn_preserves_comparison_and_native_reference(self):
        def check(s):
            live=s.preview()
            still=s.take(live)
            record=json.dumps(still.camera_record,default=str)
            original=still.image.copy()
            for angle in (0,90,180,270):
                s.args.rotate=angle
                canvas,m=render(still,s.regions.active,False,'off',still.metrics,'READY',s.args)
                expected=np.rot90(original,-angle//90)
                np.testing.assert_array_equal(canvas[:m.height,:m.width],expected)
                path,_=s.save()
                meta=json.loads(path.with_suffix('.json').read_text())
                self.assertEqual(meta['camera']['wysiwyg']['absolute_differences'],
                                 still.camera_record['wysiwyg']['absolute_differences'])
                self.assertEqual(meta['analysis'],still.metrics)
                np.testing.assert_array_equal(cv2.imread(str(path)),expected)
                np.testing.assert_array_equal(cv2.imread(str(path.parent/meta['reference_png'])),np.rot90(live.image,-angle//90))
            self.assertEqual(json.dumps(still.camera_record,default=str),record)
            np.testing.assert_array_equal(original,still.image)
        self.session(check,'--display-width','128','--display-height','128','--number','1','--save-reference')

    def test_gui_rotation_analysis_help_histogram_and_zoom_mouse(self):
        import imgcheck.gui as ui
        self.write_json()
        def check(s):
            current={}
            callback={}
            original=ui.render
            def record(shot,region,zoom,hist,metrics,status,args,**kw):
                canvas,m=original(shot,region,zoom,hist,metrics,status,args,**kw)
                current.update(role=shot.camera_record['frame_role'],angle=args.rotate,analysis=args.analysis,
                    hist=hist,background=args.hist_background,help=args.show_keys,zoom=zoom,source=region.source,
                    rect=region.xywh,mapping=m,footer=canvas.shape[0]-m.height,shot=shot,status=status)
                return canvas,m
            def script():
                compact = current['footer']
                for role in ('live','still'):
                    if role=='still':
                        yield ' ',lambda:current['role']=='still'
                    yield 't',lambda:current['analysis']=='show'
                    detailed=current['footer']
                    self.assertGreater(detailed,compact)
                    yield 'h',lambda:current['hist']=='off'
                    self.assertEqual(current['footer'],detailed)
                    yield 't',lambda:current['analysis']=='hide'
                    self.assertLessEqual(abs(current['footer']-compact),1)
                    yield 'h',lambda:current['hist']=='RGB+GRAY'
                    yield '?',lambda:current['help']
                    self.assertEqual(current['footer'],compact)
                    yield '?',lambda:not current['help']
                    self.assertLessEqual(abs(current['footer']-compact),1)
                yield 'd',lambda:current['background']=='opaque'
                yield 'u',lambda:current['source']=='manual'
                yield 'u',lambda:current['source']=='json'
                yield 'v',lambda:current['zoom']
                # Each drag starts on the same native, odd JSON region in REVIEW.
                for angle in (90,180,270,0):
                    yield 'r',lambda:current['angle']==angle
                    self.assertEqual(current['source'],'json')
                    m=current['mapping']
                    x,y,w,h=current['rect']
                    yy,xx=np.indices((h,w))
                    grid=np.dstack((xx+x,yy+y)).astype(np.float32)
                    target=(m.height,m.width) if angle in (90,270) else (m.width,m.height)
                    oracle=np.rot90(cv2.resize(grid,target,interpolation=cv2.INTER_NEAREST),-angle//90)
                    a,b=(m.width//4,m.height//4),(m.width//2,m.height//2)
                    patch=oracle[a[1]:b[1]+1,a[0]:b[0]+1]
                    low=patch.min(axis=(0,1))
                    wanted=(*low,*(patch.max(axis=(0,1))-low+1))
                    cb=callback['mouse']
                    cb(cv2.EVENT_LBUTTONDOWN,*b,0,None)
                    cb(cv2.EVENT_LBUTTONUP,*a,0,None)
                    yield '',lambda:current['rect']==wanted and current['source']=='manual'
                    yield 'u',lambda:current['source']=='json'
                # A review rotation affects S immediately without another capture.
                still=s.last
                yield 'r',lambda:current['angle']==90
                yield 's',lambda:s.number==2
                self.assertIs(s.last,still)
                path=self.cwd/'output/img-0001.png'
                np.testing.assert_array_equal(cv2.imread(str(path)),np.rot90(still.image[75:96,101:128],-1))
                yield 'l',lambda:current['role']=='live'
                # Confirm each control change reached the displayed LIVE frame before S.
                def metadata():
                    return current['shot'].camera_record['frame_metadata']
                old_exp = metadata()['ExposureTime']
                old_gain = metadata()['AnalogueGain']
                changes = (('+', lambda: metadata()['ExposureTime'] > old_exp),
                           ('2', lambda: metadata()['AnalogueGain'] > old_gain),
                           ('wr1.2,1.8\r', lambda: np.allclose(metadata()['ColourGains'], (1.2, 1.8))))
                for keys, applied in changes:
                    for key in keys[:-1]:
                        yield key,lambda:True
                    yield keys[-1],lambda:current['role']=='live' and applied()
                    self.assertIs(s.last, still)
                    self.assertEqual(s.number, 2)
                yield 'r',lambda:current['role']=='live' and current['angle']==180
                yield 'q',lambda:True
            steps=script()
            ready=lambda:bool(current)
            deadline=time.monotonic()+15
            def key(_):
                nonlocal ready
                time.sleep(.002)
                if time.monotonic()>deadline:
                    self.fail('GUI action stalled: '+str({k:v for k,v in current.items() if k not in ('shot','mapping')}))
                if not ready():
                    return -1
                char,ready=next(steps)
                return ord(char) if char else -1
            with patch.object(ui,'render',side_effect=record),patch.object(cv2,'namedWindow'),patch.object(
                cv2,'setMouseCallback',side_effect=lambda _,fn:callback.update(mouse=fn)),patch.object(cv2,'imshow'),patch.object(
                cv2,'waitKeyEx',side_effect=key),patch.object(cv2,'getWindowProperty',return_value=1),patch.object(cv2,'destroyWindow'):
                ui.run_gui(s)
        self.session(check,'--preview-mode','verified','--display-width','128','--display-height','128','--roi-source','json',
                     '--roi-px','2,3,13,19','--number','1','--no-datetime')

    def test_histograms_clipping_union_and_small_sharpness(self):
        img=np.array([[[0,255,20],[1,2,3],[255,255,255],[0,0,0],[70,100,50]]],np.uint8)
        m=analyze(img,manual_region((5,1),(0,0,4,1)),1,255)
        self.assertEqual((m['low_any'],m['high_any'],m['black'],m['white'],m['clipped_any']),(3,2,1,1,4))
        self.assertEqual(m['channels']['R']['mean'],(20+3+255)/4)
        self.assertEqual(m['histogram']['R'][20],1)
        for bins in m['histogram'].values():
            self.assertEqual(sum(bins),4)
        self.assertIsNone(m['sharpness'])

    def test_af_controls_and_rejected_mechanical_camera(self):
        fake=old.FakeCamera(af=True)
        fake.camera_controls.update(AfWindows=(None,None,None),AfMetering=(0,1,0))
        def check(s):
            self.assertEqual(s.af_window['requested'],(18,11,16,21))
            control(s.cap,'f')
            self.assertTrue(s.cap.focus_state['af_search_success'])
            control(s.cap,'c')
            control(s.cap,'m')
            self.assertTrue(s.cap.focus_state['verified'])
            control(s.cap,']')
            control(s.cap,'[')
            self.assertTrue(s.cap.focus_state['verified'])
        self.session(check,'--roi-px','2,3,16,21','--lens-position','0',af=True,fake=fake)
        def hq(s):
            with self.assertRaises(ValueError):
                control(s.cap,'f')
            self.assertEqual(s.af_window['status'],'unsupported')
        self.session(hq)
        with self.assertRaises(RuntimeError):
            self.session(lambda _:None,'--af-lock')

    def test_single_and_lock_wait_for_current_scan_and_use_its_lens(self):
        # Old Continuous frames are still in flight when the operator selects single AF.
        # Even a Focused frame returned after Start does not identify the new scan.
        enums = old.LC.controls
        for cli, gui, lock in [('--af-mode', None, False), ('--af-lock', None, True),
                               (None, 'f', False), (None, 'm', True)]:
            with self.subTest(cli=cli, gui=gui):
                camera = old.FakeCamera(af=True)
                camera.af_prepare = [
                    {'AfMode': 2, 'AfState': 1, 'LensPosition': 8.},
                    {'AfMode': 2, 'AfState': 2, 'LensPosition': 8.},
                    {'AfMode': 2, 'AfState': 0}, {'AfState': 0},
                    {'AfState': 0}, {'AfState': 0}]
                camera.af_scan = [
                    {'SensorTimestamp': 1, 'AfState': 1},
                    {'SensorTimestamp': 2, 'AfState': 2, 'LensPosition': 9.},
                    {'AfState': 0}, {'AfState': 2, 'LensPosition': 8.},
                    {'AfState': 1, 'LensPosition': 2.}, {'AfState': 1, 'LensPosition': 3.},
                    {'AfState': 2, 'LensPosition': 3.5}]

                def confirm(session):
                    if gui:
                        control(session.cap, gui)
                    self.assertTrue(session.cap.focus_state['af_search_success'])
                    self.assertEqual(session.cap.focus_state['method'], 'af-lock' if lock else 'single')
                    if lock:
                        self.assertTrue(session.cap.focus_state['verified'])
                        self.assertEqual(session.cap.focus_target, 3.5)
                        self.assertEqual(camera.controls['LensPosition'], 3.5)
                        self.assertEqual(camera.controls['AfMode'], enums.AfModeEnum.Manual)
                    else:
                        self.assertEqual(camera.controls['AfMode'], enums.AfModeEnum.Auto)
                        self.assertFalse(any('LensPosition' in write for write in camera.history))
                    transitions = camera.af_transitions
                    self.assertEqual([r[0] for r in transitions],
                                     [enums.AfTriggerEnum.Cancel,enums.AfTriggerEnum.Start])
                    cancelled, started = [r[1] for r in transitions]
                    self.assertGreaterEqual(started - cancelled, 6)
                    idle = [r.metadata for r in camera.requests[started-3:started]]
                    self.assertTrue(all(r['AfMode'] == 1 and r['AfState'] == 0 for r in idle))
                    seen = [r.metadata for r in camera.requests[started:]]
                    search = session.cap.focus_state['search']
                    self.assertGreater(search['focused_ns'], search['scan_started_ns'])
                    focused = next(r for r in seen if r['SensorTimestamp'] == search['focused_ns'])
                    self.assertEqual((focused['AfState'], focused['LensPosition']), (2,3.5))
                    self.assertEqual(search['lens_position'], 3.5)

                args = ['--af-mode','auto'] if cli=='--af-mode' else ([cli] if cli else [])
                self.session(confirm,*args,af=True,fake=camera)
                self.assertTrue(all(r.released for r in camera.requests))

    def test_repeated_gui_lock_requires_a_new_search(self):
        camera = old.FakeCamera(af=True)
        # The IMX708 metadata seen on tr2 has AfState and LensPosition, without AfMode.
        camera.af_reports_mode = False
        def check(session):
            for target in (0., 4.25):
                camera.af_scan = [{'AfState': 1}, {'AfState': 2, 'LensPosition': target}]
                control(session.cap, 'm')
                self.assertTrue(session.cap.focus_state['verified'])
                self.assertEqual(session.cap.focus_target, target)
            self.assertEqual([r[0] for r in camera.af_transitions],[1,0,1,0])
        self.session(check, af=True, fake=camera)
        self.assertTrue(all(r.released for r in camera.requests))

    def test_invalid_or_unsuccessful_search_never_locks_or_publishes(self):
        outcomes = {
            'failed': [{'AfState': 1}, {'AfState': 3}],
            'cancelled': [{'AfState': 1}, {'AfState': 0}],
            'no scan': [{'AfState': 2, 'LensPosition': 8.}, TimeoutError('test deadline')],
            'stale cycle': [{'AfState': 1, 'SensorTimestamp': 1},
                            {'AfState': 2, 'LensPosition': 8., 'SensorTimestamp': 2},
                            TimeoutError('test deadline')],
            'missing timestamp': [{'AfState': 1, 'SensorTimestamp': None},
                                  {'AfState': 2, 'LensPosition': 8.}, TimeoutError('test deadline')],
            'missing exposure': [{'AfState': 1, 'ExposureTime': None},
                                 {'AfState': 2, 'LensPosition': 8.}, TimeoutError('test deadline')],
            'wrong mode': [{'AfMode': 2, 'AfState': 1}, {'AfMode': 2, 'AfState': 2},
                           TimeoutError('test deadline')],
            'missing state': [{'AfState': 1}, {}, TimeoutError('test deadline')],
            'missing lens': [{'AfState': 1}, {'AfState': 2, 'LensPosition': None}],
            'non-finite lens': [{'AfState': 1}, {'AfState': 2, 'LensPosition': float('nan')}],
            'outside limits': [{'AfState': 1}, {'AfState': 2, 'LensPosition': 16.}],
            'unfinished': [{'AfState': 1}, TimeoutError('test deadline')],
        }
        for label, frames in outcomes.items():
            for option in (['--af-mode','auto'], ['--af-lock']):
                with self.subTest(outcome=label, option=option):
                    camera = old.FakeCamera(af=True)
                    camera.af_scan = frames
                    with self.assertRaises((RuntimeError, ValueError, TimeoutError)):
                        self.session(lambda _: self.fail('invalid search allowed GUI startup'),
                                     '--once', *option, af=True, fake=camera)
                    self.assertTrue(camera.closed)
                    self.assertTrue(all(r.released for r in camera.requests))
                    self.assertFalse(any('LensPosition' in write for write in camera.history))
                    self.assertFalse(any((self.cwd/'output').rglob('*.png')))

    def test_failed_capture_preserves_pixels_and_release(self):
        def check(s):
            first=s.take()
            s.cap.picam.real.array_error=True
            with self.assertRaises(RuntimeError):
                s.take()
            self.assertIs(s.last,first)
            image,_=s.save()
            np.testing.assert_array_equal(cv2.imread(str(image)),first.image)
        self.session(check)

    def test_no_overwrite_rollback_and_numbering(self):
        def check(s):
            with self.assertRaises(ValueError):
                s.save()
            s.take()
            with patch('imgcheck.review.json_bytes',side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    s.save()
            self.assertEqual(list(s.args.output_dir.iterdir()),[])
            self.assertEqual(s.number,1)
            p,_=s.save()
            self.assertEqual(p.name,'img-0001.png')
            s.number=1
            before=p.read_bytes()
            with self.assertRaises(FileExistsError):
                s.save()
            self.assertEqual(before,p.read_bytes())
            self.assertEqual(s.number,1)
        self.session(check,'--number','1','--no-datetime')
        t=datetime.fromisoformat('2026-11-11T10:45:12.384271+02:00')
        self.assertEqual(image_stem(app.arguments([]),t,None),'img-20261111-104512-384271')
        self.assertEqual(image_stem(app.arguments(['--number','1']),t,1),'img-20261111-104512-0001')

    def test_headless_public_entry_metadata(self):
        self.session(lambda _:self.fail(),'--once','--shutter','20000','--format','jpg')
        (p,)=list((self.cwd/'output').glob('*.json'))
        meta=json.loads(p.read_text())
        self.assertEqual(cv2.imread(str(p.with_suffix('.jpg'))).shape,(96,128,3))
        self.assertEqual(meta['camera']['camera']['model'], 'test-hq')
        self.assertNotIn('id', meta['camera']['camera'])
        from PIL import Image
        with Image.open(p.with_suffix('.jpg')) as image:
            exif = image.getexif()
            self.assertEqual(exif[272], 'test-hq')
            actual = meta['camera']['frame_metadata']['ExposureTime']
            self.assertAlmostEqual(float(exif.get_ifd(34665)[33434]), actual / 1e6)
        self.assertEqual(meta['camera']['sensor_mode']['size'],[128,96])
        for key in ('acquisition_ns','settle_verify_ns','roi_ns','analysis_ns','cycle_ns','encode_ns','image_write_ns'):
            self.assertGreater(meta['timing_ns'][key],0)
        self.assertIsNone(meta['timing_ns']['display_ns'])


if __name__=='__main__':
    unittest.main(verbosity=2)
