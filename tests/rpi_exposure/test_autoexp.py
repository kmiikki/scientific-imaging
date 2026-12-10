"""Offline USB v0.13 oracle, Picamera2 readback and output regression tests."""
import ast
import contextlib
import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path
from PIL import Image
import sys
import tempfile
import textwrap
import unittest
from unittest.mock import patch
import numpy as np

ROOT = Path(__file__).resolve().parents[2]
def load(name,path):
    spec=importlib.util.spec_from_file_location(name,path)
    module=importlib.util.module_from_spec(spec);sys.modules[name]=module;spec.loader.exec_module(module)
    return module
p=load('rpi_exp',ROOT/'apps/calibration/exposure/autoexp-rpi.py')
u=load('usb_exp_oracle',ROOT/'apps/calibration/exposure/autoexp-usb.py')
source=(ROOT/'apps/calibration/exposure/autoexp-usb.py').read_text()
start=source.index('        def low_pass(');end=source.index('        # The verification measurement already')
exec('def oracle(args,rules,exposure_info,exposure_seed_control,exposure_seed_requested_ms,evaluate,cache):\n'+textwrap.indent(textwrap.dedent(source[start:end]),'    ')+'    return result',u.__dict__)

def args(*extra):
    with patch.object(sys,'argv',['autoexp',*extra]):return p.parse_args()

def simulation(module,search,a,curve,verify=None):
    info=module.ControlInfo('exp','int',100,2000,1,300)
    rules=module.build_rules(a);cache={};rows=[]
    def evaluate(value,phase,*,reuse=True,**kw):
        if reuse and value in cache:return cache[value]
        color=(verify if not reuse and verify else curve)(value)
        frame=np.broadcast_to(np.asarray(color,dtype=np.uint8),(20,20,3)).copy()
        m=p.make_measurement(len(rows)+1,phase,value,frame,(0,0,20,20),rules)
        rows.append(m)
        if reuse:cache[value]=m
        return m
    result=search(a,rules,info,300,a.exposure,evaluate,cache)
    return result,rows

class Regression(unittest.TestCase):
    def test_preview_size_preserves_aspect_and_bounds(self):
        for width,height,expected in ((320,240,(640,480)),(1280,720,(1200,675)),
                                      (1280,1024,(1125,900)),(320,960,(300,900))):
            size=p.preview_size(width,height)
            self.assertEqual(size,expected)
            self.assertLessEqual(size[0],1200);self.assertLessEqual(size[1],900)
            self.assertAlmostEqual(size[0]/size[1],width/height,places=6)

    def test_preview_fills_window_without_changing_native_pixels(self):
        frame=np.arange(720*1280*3,dtype=np.uint32).astype(np.uint8).reshape(720,1280,3)
        original=frame.copy();bounds=(480,240,320,240)
        with patch.object(p.cv2,'namedWindow') as window:
            p.init_preview_window(320,240)
        window.assert_called_once_with(p.PREVIEW_WINDOW_NAME,p.cv2.WINDOW_AUTOSIZE|p.cv2.WINDOW_GUI_NORMAL)
        with patch.object(p,'draw_preview_text'),patch.object(p.cv2,'imshow') as show,patch.object(p.cv2,'waitKey',return_value=255):
            p.show_preview(frame,bounds,exposure_ms=8,status='measurement',target=127.5)
        displayed=show.call_args.args[1]
        self.assertEqual(displayed.shape,(480,640,3))
        self.assertTrue(np.array_equal(displayed[::2,::2],original[240:480,480:800]))
        self.assertTrue(np.array_equal(frame,original))
        self.assertFalse(np.shares_memory(frame,displayed))

    def test_pinned_search_oracle(self):
        self.assertEqual(hashlib.sha256(source[start:end].encode()).hexdigest(),'3931b93197822e25a70fbec6ce3a6bd536ccad51499dd8aad334521710fc5b31')
    def test_usb_search_oracle(self):
        for target in ('30','127.5','220','max'):
            for flags in ([],['--high','180'],['--low','40'],['--ignore-low','--ignore-high'],['--high-r','120','--ignore-high-b']):
                a=args('-t',target,*flags)
                for gamma in (.6,1.,1.8):
                    curve=lambda v:np.clip(np.array([.9,1.,1.1])*255*(v/2200)**gamma,0,255)
                    with contextlib.redirect_stdout(io.StringIO()):
                        expected,er=simulation(u,u.oracle,a,curve)
                        actual,ar=simulation(p,p.optimize,a,curve)
                    self.assertEqual(actual.status,expected.status)
                    self.assertEqual([(r.control_value,r.phase,r.accepted) for r in ar],[(r.control_value,r.phase,r.accepted) for r in er])
                    self.assertEqual(actual.selected.control_value,expected.selected.control_value)
                    self.assertTrue(actual.selected.phase.startswith('verify'))
    def test_target_and_max(self):
        curve=lambda v:[min(255,v/8)]*3
        for target in ('127','max'):
            r,rows=simulation(p,p.optimize,args('-t',target,'--high','200'),curve)
            self.assertTrue(r.selected.accepted)
            if target=='127':self.assertLessEqual(abs(r.selected.rgb_mean-127),1)
            else:self.assertEqual(r.selected.control_value,1599)
    def test_ignore_preserves_raw_and_bgr(self):
        a=args('--ignore-high-r');rules=p.build_rules(a)
        m=p.make_measurement(1,'test',100,np.full((20,20,3),(10,20,255),np.uint8),(0,0,20,20),rules)
        self.assertEqual(m.r.mean,255);self.assertEqual(m.b.mean,10)
        self.assertTrue(m.high_exceeded);self.assertFalse(m.high_blocking);self.assertTrue(m.accepted)
    def test_no_safe_and_verification(self):
        frame=lambda v:[0,128,255]
        r,_=simulation(p,p.optimize,args(),frame)
        self.assertEqual(r.status,'NO SAFE EXPOSURE')
        r,rows=simulation(p,p.optimize,args('-t','100'),lambda v:[v/10]*3,verify=frame)
        self.assertEqual(r.status,'NO SAFE EXPOSURE');self.assertFalse(r.selected.accepted)
    def test_verification_corrects_high_boundary(self):
        a=args('-t','max','--high','200')
        curve=lambda v:[min(255,v/8)]*3
        changed=lambda v:[min(255,v/8+1)]*3
        r,rows=simulation(p,p.optimize,a,curve,verify=changed)
        expected,er=simulation(u,u.oracle,a,curve,verify=changed)
        self.assertTrue(r.selected.accepted)
        self.assertEqual(r.selected.control_value,expected.selected.control_value)
        self.assertTrue(any(m.phase=='verify-high' for m in rows))
    def test_seed_warning_and_unique_directory(self):
        m=p.make_measurement(1,'start',100,np.zeros((20,20,3),np.uint8),(0,0,20,20),p.build_rules(args()))
        self.assertIsNotNone(p.user_seed_safety_warning(m,True))
        self.assertIsNone(p.user_seed_safety_warning(m,False))
        with tempfile.TemporaryDirectory() as td:
            a=p.create_run_directory(Path(td),'same');b=p.create_run_directory(Path(td),'same')
            self.assertNotEqual(a,b)
    def test_units_limits_and_bad_seeds(self):
        controls={'ExposureTime':(13,200000,1000),'FrameDurationLimits':(1000,100000,10000)}
        info=p.exposure_limits(controls)
        self.assertEqual(info.maximum,100000);self.assertEqual(info.step,1)
        self.assertEqual(p.exposure_ms_to_control(info,1.234),1234)
        self.assertEqual(p.exposure_limits(controls,50).maximum,20000)
        for v in (-1,float('nan'),float('inf'),0,.001,101):
            with self.assertRaises(ValueError):p.exposure_ms_to_control(info,v)
    def test_invalid_cli(self):
        for flags in (['-e','nan'],['-g','0'],['-c','5500'],['--fps','0'],['--settle','nan'],['--camera','-1']):
            with self.assertRaises(ValueError):p.validate_args(args(*flags))
    def test_roi_shared_compatibility(self):
        roi=load('exp_roi_tool',ROOT/'shared/usb-tools/camera_tests_10/roi_common.py')
        with tempfile.TemporaryDirectory() as td:
            f=Path(td)/'roi.json';f.write_text(json.dumps(roi.create_roi(1280,720,100,100,320,240)))
            r,_=p.roi_from_json(f,1280,720);self.assertEqual(r.rect(1280,720),(100,100,420,340))
            with self.assertRaises(ValueError):p.roi_from_json(f,640,360)
            r,_=p.roi_from_json(f,640,360,True);self.assertEqual(r.rect(640,360),(50,50,210,170))
    def test_output_and_plots(self):
        a=args();r,rows=simulation(p,p.optimize,a,lambda v:[min(254,v/8)]*3)
        with tempfile.TemporaryDirectory() as td:
            path=Path(td);md=[{'metadata':{'ExposureTime':r.selected.control_value-3}}]
            p.save_results(path,a,r,rows,md,(0,0,20,20),p.build_rules(a),{})
            data=json.loads((path/'autoexp-summary.json').read_text())
            self.assertEqual(data['reported_exposure_us'],r.selected.control_value-3)
            self.assertEqual(data['requested_exposure_us'],r.selected.control_value)
            self.assertEqual(data['exposure_difference_us'],-3)
            self.assertEqual(data['exposure_tolerance_us'],max(50,.01*r.selected.control_value))
            self.assertTrue(data['exposure_readback_passed'])
            with (path/'autoexp-data.csv').open() as f:records=list(csv.DictReader(f))
            self.assertEqual(len(records),len(rows))
            self.assertTrue((path/'autoexp-hist.png').exists())
            for name in ('autoexp-img.png', 'autoexp-roi.png'):
                image = path / name
                self.assertEqual(data['image_sha256'][name], hashlib.sha256(image.read_bytes()).hexdigest())
                with Image.open(image) as saved:
                    exposure = saved.getexif().get_ifd(34665)[33434]
                    self.assertAlmostEqual(float(exposure), (r.selected.control_value - 3) / 1_000_000)

    def test_usb_result_omits_unsynchronized_exposure(self):
        frame = np.full((20, 20, 3), (10, 20, 30), dtype=np.uint8)
        roi = frame[:12, :9]
        with tempfile.TemporaryDirectory() as td, patch.object(sys, 'argv', [
                'autoexp-usb', '--device', '/nonexistent/fixture', '--artist', 'Tester']):
            directory = Path(td)
            result_args = u.parse_args()
            from types import SimpleNamespace
            sample = SimpleNamespace(frame_received_at='2026-12-10T12:23:34.012345+02:00', evaluation=4)
            u.save_result_images(directory / 'frame.png', directory / 'roi.png', frame, roi, result_args, sample)
            for name, pixels in (('frame.png', frame), ('roi.png', roi)):
                with Image.open(directory / name) as image:
                    self.assertEqual(image.info['Author'], 'Tester')
                    exif = image.getexif().get_ifd(34665)
                    self.assertEqual((exif[40962], exif[40963]), image.size)
                    self.assertEqual(exif[36867], '2026:12:10 12:23:34')
                    self.assertNotIn(33434, exif)
                    np.testing.assert_array_equal(np.array(image), pixels[:, :, ::-1])

class FakeRequest:
    def __init__(self,md):self.md=md;self.released=False
    def make_array(self,name):return np.zeros((20,20,3),np.uint8)
    def get_metadata(self):return self.md
    def release(self):self.released=True
class FakeCamera:
    def __init__(self):self.command=300;self.old=300;self.delay=0;self.n=0;self.requests=[];self.commands=[]
    def set_controls(self,c):self.old=self.command;self.command=c['ExposureTime'];self.delay=2;self.commands.append(c)
    def capture_request(self,wait=False):return object()
    def wait(self,job,timeout):
        self.n+=1;value=self.old if self.delay else self.command;self.delay=max(0,self.delay-1)
        r=FakeRequest(dict(ExposureTime=value-3,AnalogueGain=1.,ColourGains=(1.,1.),FrameDuration=5000,SensorTimestamp=self.n))
        self.requests.append(r);return r
    def cancel_all_and_flush(self):pass
class CameraProtocol(unittest.TestCase):
    def backend(self):
        cam=FakeCamera();b=p.PiExposure(cam,args('--settle','0','--settle-min-frames','2'))
        b.info=p.ControlInfo('ExposureTime','int',100,2000,1,300);b.frame_min=100;b.frame_max=5000;b.gain=1.;b.colour=(1.,1.)
        return b
    def test_stale_and_quantized_frames(self):
        b=self.backend();frame,md,_,_=b.measure(301)
        self.assertEqual(md['ExposureTime'],298)
        self.assertEqual(len(b.camera.commands),2)
        self.assertTrue(all(r.released for r in b.camera.requests))
        self.assertGreaterEqual(len(b.audit),8)
    def test_missing_metadata_wrong_gains(self):
        b=self.backend()
        self.assertFalse(b.matches({},300))
        md=dict(ExposureTime=300,AnalogueGain=2.,ColourGains=(1.,1.),FrameDuration=5000)
        self.assertFalse(b.matches(md,300))
    def test_duplicate_timestamp_release(self):
        b=self.backend();b.capture(1);b.camera.n=0
        with self.assertRaises(RuntimeError):b.capture(1)
        self.assertTrue(b.camera.requests[-1].released)


class ExposureReadback(unittest.TestCase):
    def test_absolute_floor_and_relative_examples(self):
        for requested,tolerance in ((1000,50),(5000,50),(10000,100),(100000,1000),(500000,5000)):
            with self.subTest(requested=requested):
                check=p.exposure_readback(requested,requested)
                self.assertEqual(check['exposure_tolerance_us'],tolerance)
                self.assertTrue(check['exposure_readback_passed'])

    def test_inclusive_boundaries_and_both_rejection_directions(self):
        for requested,tolerance in ((1000,50),(10000,100),(100000,1000),(500000,5000)):
            for sign in (-1,1):
                with self.subTest(requested=requested,sign=sign):
                    self.assertTrue(p.exposure_readback(requested,requested+sign*tolerance)['exposure_readback_passed'])
                    self.assertFalse(p.exposure_readback(requested,requested+sign*(tolerance+1))['exposure_readback_passed'])

    def test_imx708_readback_and_clearly_wrong_exposures(self):
        check=p.exposure_readback(100000,99549)
        self.assertEqual(check['requested_exposure_us'],100000)
        self.assertEqual(check['reported_exposure_us'],99549)
        self.assertEqual(check['exposure_difference_us'],-451)
        self.assertEqual(check['exposure_tolerance_us'],1000)
        self.assertTrue(check['exposure_readback_passed'])
        for reported in (50000,90000,110000,None,float('nan'),float('inf')):
            rejected=p.exposure_readback(100000,reported)
            self.assertFalse(rejected['exposure_readback_passed'])
            self.assertEqual(rejected['exposure_tolerance_us'],1000)

    def backend(self):
        class Quantized(FakeCamera):
            def __init__(self):
                super().__init__();self.command=self.old=100000;self.inject_old=False
            def wait(self,job,timeout):
                value=self.old if self.delay else self.command
                r=super().wait(job,timeout)
                r.md.update(ExposureTime=99549 if value>=99000 else value-14,FrameDuration=200000)
                if self.inject_old and self.command>=99000:
                    r.md['SensorTimestamp']=1;self.inject_old=False
                return r
        b=p.PiExposure(Quantized(),args('--settle','0','--settle-min-frames','2'))
        b.info=p.ControlInfo('ExposureTime','int',1000,200000,1,100000)
        b.frame_min=1000;b.frame_max=200000;b.gain=1.;b.colour=(1.,1.)
        return b

    def test_close_candidates_drain_old_candidate_and_fence_frames(self):
        b=self.backend()
        for candidate in (100000,100001):
            start=len(b.audit)
            _,md,_,_=b.measure(candidate)
            self.assertEqual(md['ExposureTime'],99549)
            rows=b.audit[start:];fences=[r for r in rows if r['phase']=='fence'];measured=[r for r in rows if r['phase']=='measurement']
            # A previous candidate fits the new broad tolerance, but cannot prove a fence.
            self.assertTrue(p.exposure_readback(candidate,fences[0]['metadata']['ExposureTime'])['exposure_readback_passed'])
            self.assertFalse(fences[0]['accepted_readback'])
            self.assertEqual(fences[-1]['exposure_tolerance_us'],50)
            # Delayed fence frames cannot become candidate measurements.
            self.assertEqual(measured[0]['metadata']['ExposureTime'],49986)
            self.assertFalse(measured[0]['accepted_readback'])
            self.assertTrue(measured[-1]['accepted_readback'])
            self.assertTrue(measured[-1]['fence_provenance_passed'])
            self.assertEqual(measured[-1]['exposure_readback_policy'],'absolute-relative')
            proof=measured[-1]['confirmed_fence']
            self.assertGreater(md['SensorTimestamp'],proof['sensor_timestamp'])
            self.assertEqual(proof['reported_exposure_us'],49986)
        self.assertEqual([c['ExposureTime'] for c in b.camera.commands],[50000,100000,50000,100001])
        self.assertTrue(all(r.released for r in b.camera.requests))

    def test_buffered_old_timestamp_after_fence_is_rejected(self):
        b=self.backend();b.measure(100000);b.camera.inject_old=True
        with self.assertRaisesRegex(RuntimeError,'non-increasing'):
            b.measure(100001)
        self.assertTrue(b.camera.requests[-1].released)

    def test_broad_candidate_interval_must_not_overlap_strict_fence(self):
        for minimum,maximum,candidate in ((100000,100400,100200),(98950,100000,100000)):
            b=self.backend();b.info=p.ControlInfo('ExposureTime','int',minimum,maximum,1,candidate)
            with self.assertRaisesRegex(RuntimeError,'intervals overlap'):
                b.measure(candidate)
            self.assertEqual(b.camera.commands,[])

    def test_exposure_pass_alone_cannot_accept_a_fence_readback(self):
        b=self.backend()
        proof=dict(requested_exposure_us=99500,sensor_timestamp=0,strict_tolerance_us=50)
        with patch.object(p.time,'monotonic',side_effect=[0,0,.01,.02,20]):
            with self.assertRaisesRegex(RuntimeError,'readback timeout'):
                b.confirm(100000,'measurement',fence=proof)
        row=b.audit[-1]
        self.assertTrue(row['exposure_readback_passed'])
        self.assertFalse(row['fence_provenance_passed'])
        self.assertFalse(row['accepted_readback'])

    def test_gain_wb_and_frame_duration_checks_remain_strict(self):
        b=self.backend();md=dict(ExposureTime=99549,AnalogueGain=1.,ColourGains=(1.,1.),FrameDuration=200000)
        self.assertTrue(b.matches(md,100000))
        self.assertFalse(b.matches(md,100000,strict_fence=True))
        for changes in (dict(AnalogueGain=1.03),dict(ColourGains=(1.,1.0001)),dict(FrameDuration=99548)):
            self.assertFalse(b.matches(dict(md,**changes),100000))

    def test_existing_option_controls_fence_only(self):
        b=self.backend();b.args.exposure_tolerance_us=5
        md=dict(ExposureTime=950,AnalogueGain=1.,ColourGains=(1.,1.),FrameDuration=200000)
        self.assertTrue(b.matches(md,1000))
        self.assertFalse(b.matches(md,1000,strict_fence=True))
        b.args.exposure_tolerance_us=1000;md['ExposureTime']=1100
        self.assertFalse(b.matches(md,1000))
        self.assertTrue(b.matches(md,1000,strict_fence=True))


class FullFake(FakeCamera):
    sensor_modes=[{'size':(1280,720),'bit_depth':10}]
    camera_properties={'PixelArraySize':(1280,720),'Model':'synthetic'}
    camera_controls={'ExposureTime':(100,2000,300),'FrameDurationLimits':(100,5000,5000),
                     'AnalogueGain':(1.,8.,1.),'ColourGains':(.1,8.,1.),'AeEnable':(False,True,True),'AwbEnable':(False,True,True)}
    def create_preview_configuration(self,**kw):return kw
    def configure(self,c):self.config=c
    def camera_configuration(self):return self.config
    def start(self):self.started=True
    def stop(self):self.stopped=True
    def close(self):self.closed=True
    def set_controls(self,c):
        if 'ExposureTime' not in c:c=dict(c,ExposureTime=300)
        super().set_controls(c)
    def wait(self,job,timeout):
        r=super().wait(job,timeout)
        r.make_array=lambda name: np.full((20,20,3),min(254,round(r.md['ExposureTime']/8)),np.uint8)
        return r

def fake_picamera2(camera):
    def factory(index):
        return camera
    factory.global_camera_info = lambda: [{'Num': 0, 'Model': 'imx708'}]
    return factory


class Lifecycle(unittest.TestCase):
    def test_interrupt_during_close_is_deferred_and_exit_recorded(self):
        import types
        camera=FullFake()
        def close():
            p.signal.getsignal(p.signal.SIGINT)(p.signal.SIGINT,None)
            camera.closed=True
        camera.close=close
        modules={'picamera2':types.SimpleNamespace(Picamera2=fake_picamera2(camera)),
                 'libcamera':types.SimpleNamespace(ColorSpace=types.SimpleNamespace(Sycc=lambda:'SYCC'))}
        with tempfile.TemporaryDirectory() as td,patch.dict(sys.modules,modules):
            argv=['autoexp','--width','20','--height','20','--roi-width','20','--roi-height','20',
                  '-e','.3','-t','40','--settle','0','--startup-s','0','--no-figures','--output-dir',td]
            original=p.signal.getsignal(p.signal.SIGINT)
            with patch.object(p,'find_roi_json',return_value=None),patch.object(sys,'argv',argv),contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(p.main(),130)
            self.assertTrue(camera.closed);self.assertTrue(camera.stopped)
            self.assertEqual(p.signal.getsignal(p.signal.SIGINT),original)
            summary=json.loads(next(Path(td).glob('*/*-summary.json')).read_text())
            self.assertEqual(summary['exit_code'],130)
            self.assertTrue(summary['execution_interrupted_during_cleanup'])
            self.assertIn('exit code 130',next(Path(td).glob('*/*.log')).read_text())

    def test_full_fake_run_and_cleanup(self):
        import types
        camera=FullFake()
        modules={'picamera2':types.SimpleNamespace(Picamera2=fake_picamera2(camera)),
                 'libcamera':types.SimpleNamespace(ColorSpace=types.SimpleNamespace(Sycc=lambda:'SYCC'))}
        with tempfile.TemporaryDirectory() as td,patch.dict(sys.modules,modules):
            argv=['autoexp','--width','20','--height','20','--roi-width','20','--roi-height','20',
                  '-e','.3','-t','40','--settle','0','--startup-s','0','--no-figures','--verbose','--output-dir',td]
            # A developer's working-directory ROI is unrelated to this fake stream.
            with patch.object(p,'find_roi_json',return_value=None),patch.object(sys,'argv',argv),contextlib.redirect_stdout(io.StringIO()) as console:
                self.assertEqual(p.main(),0)
            for label in ('Requested exposure:','Reported exposure:','Readback difference: -0.003 ms',
                          'Readback tolerance: 0.050 ms (max of 0.050 ms and 1%)','Readback check: PASS'):
                self.assertIn(label,console.getvalue())
            summaries=list(Path(td).glob('*/*-summary.json'));self.assertEqual(len(summaries),1)
            summary=json.loads(summaries[0].read_text());self.assertTrue(summary['measurements'][-1]['accepted'])
            readback=summary['readbacks'][-1]
            self.assertEqual(readback['requested_exposure_us'],summary['requested_exposure_us'])
            self.assertEqual(readback['reported_exposure_us'],readback['metadata']['ExposureTime'])
            self.assertEqual(readback['exposure_difference_us'],readback['reported_exposure_us']-readback['requested_exposure_us'])
            self.assertTrue(readback['exposure_readback_passed'])
            self.assertTrue(camera.closed);self.assertTrue(camera.stopped)
    def test_configure_failure_closes(self):
        import types
        camera=FullFake();camera.configure=lambda c:(_ for _ in ()).throw(RuntimeError('configure failure'))
        modules={'picamera2':types.SimpleNamespace(Picamera2=fake_picamera2(camera)),
                 'libcamera':types.SimpleNamespace(ColorSpace=types.SimpleNamespace(Sycc=lambda:'SYCC'))}
        with patch.dict(sys.modules,modules),patch.object(sys,'argv',['autoexp']),contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(p.main(),1)
        self.assertTrue(camera.closed)


class BoundedRpiSearch(unittest.TestCase):
    def test_recorded_imx708_status_contradiction(self):
        fixture=json.loads((Path(__file__).parent/'fixtures/imx708-accepted-no-safe.json').read_text())
        self.assertEqual(fixture['status'],'NO SAFE EXPOSURE')
        record=fixture['final_measurement']
        for key in ('r','g','b'):record[key]=p.ChannelStats(**record[key])
        final=p.Measurement(**record)
        self.assertTrue(final.accepted)
        info=p.ControlInfo('ExposureTime','int',9,200000,1,final.control_value)
        result=p.bounded_verification(args('-t','max'),info,final,fixture['status'],
                                     lambda *a,**kw:final,{})
        self.assertEqual(result.status,'SAFE - SEARCH INCOMPLETE')
        self.assertFalse(result.goal_reached);self.assertTrue(result.final_safe)

    def rig(self, curve, *, target='max', lo=100, hi=3000, quantum=20):
        a=args('-t',target);info=p.ControlInfo('ExposureTime','int',lo,hi,1,lo)
        tracker=p.ExposureReadbackTracker();cache={};rows=[]
        def evaluate(v,phase,*,reuse=True,**kw):
            if reuse and v in cache:return cache[v]
            reported=max(1,v//quantum*quantum)
            value=curve(v,reported,phase)
            frame=np.full((20,20,3),value,np.uint8) if np.isscalar(value) else np.broadcast_to(np.array(value,np.uint8),(20,20,3)).copy()
            m=p.make_measurement(len(rows)+1,phase,v,frame,(0,0,20,20),p.build_rules(a))
            m.readback=tracker.observe({'camera':1,'gain':1.},v,reported,phase='measurement',verified=True)
            rows.append(m)
            if reuse:cache[v]=m
            return m
        return a,info,tracker,cache,rows,evaluate

    def test_duplicates_probe_next_distinct_setting_with_fresh_rgb(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if phase=='search' or r<1000 else 255)
        selected=ev(1009,'search')
        result=p.bounded_verification(a,info,selected,'OK',ev,cache)
        self.assertTrue(result.final_safe);self.assertTrue(result.quantization_limited)
        self.assertEqual(result.status,'SAFE - SEARCH INCOMPLETE')
        self.assertFalse(result.goal_reached)
        self.assertLess(result.selected.readback['reported_exposure_us'],1000)
        self.assertGreaterEqual(result.correction_attempts,3)
        self.assertLessEqual(result.correction_attempts,p.MAX_CORRECTION_PROBES)
        self.assertTrue(all(m.phase.startswith('verify') for m in rows[1:]))
        self.assertTrue(any(m.readback['different_request_same_setting'] and not m.accepted for m in rows[2:]))

    def test_budget_and_camera_limit_are_explicit(self):
        for hi,quantum,expected in [(125,100,'camera_limit_reached'),(200000,2,'correction_budget_exhausted')]:
            a,info,t,cache,rows,ev=self.rig(lambda *x:0,hi=hi,quantum=quantum)
            result=p.bounded_verification(a,info,ev(100,'search'),'NO SAFE EXPOSURE',ev,cache)
            self.assertEqual(result.termination_reason,expected)
            self.assertFalse(result.final_safe);self.assertFalse(result.search_complete)
            self.assertLessEqual(len(rows),p.MAX_CORRECTION_PROBES+2)
            self.assertTrue(all(100<=m.control_value<=hi for m in rows))
            self.assertEqual(sorted(m.control_value for m in rows[1:]),[m.control_value for m in rows[1:]])

    def test_safe_after_failed_search_is_not_ok_or_no_safe(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if phase=='verify' else 255)
        result=p.bounded_verification(a,info,ev(1000,'search'),'NO SAFE EXPOSURE',ev,cache)
        self.assertTrue(result.final_safe);self.assertFalse(result.search_complete)
        self.assertEqual(result.status,'SAFE - SEARCH INCOMPLETE')
        self.assertEqual(result.termination_reason,'safe_only_after_verification')

    def test_final_rejection_overrides_safe_history(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if phase=='search' else [0,128,255])
        result=p.bounded_verification(a,info,ev(1000,'search'),'OK',ev,cache)
        self.assertFalse(result.final_safe);self.assertEqual(result.status,'FINAL VERIFICATION FAILED')
        self.assertEqual(p.result_outcome(result)['final_image_role'],'rejected-diagnostic')
        self.assertIsNone(result.best_safe_control)

    def test_safe_fallback_requires_new_verification(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if phase=='search' or v==500 else [0,128,255])
        ev(500,'search');selected=ev(1000,'search')
        result=p.bounded_verification(a,info,selected,'OK',ev,cache)
        self.assertEqual(rows[-1].phase,'verify-fallback');self.assertEqual(result.selected.control_value,500)
        self.assertTrue(result.final_safe);self.assertFalse(result.search_complete)

    def test_fallback_never_reverses_established_correction_direction(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if phase in ('search','verify-fallback') else 255)
        ev(900,'search');ev(980,'search');selected=ev(1000,'search')
        result=p.bounded_verification(a,info,selected,'OK',ev,cache)
        self.assertEqual(rows[-1].phase,'verify-fallback')
        self.assertLessEqual(rows[-1].control_value,rows[-2].control_value)
        self.assertEqual(result.selected.control_value,900)
        self.assertEqual(result.best_safe_control,980)  # Historical observation, not the final image.
        self.assertTrue(result.final_safe);self.assertFalse(result.goal_reached)

    def test_fallback_requires_reported_setting_in_correction_direction(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if phase=='search' else 255)
        safe=ev(900,'search');selected=ev(1000,'search')
        # A stale or inconsistent confirmed value must not be used to infer
        # progress merely because its requested value is lower.
        safe.readback=dict(safe.readback,reported_exposure_us=1200)
        result=p.bounded_verification(a,info,selected,'OK',ev,cache)
        self.assertNotEqual(rows[-1].phase,'verify-fallback')
        self.assertEqual(result.correction_attempts,p.MAX_CORRECTION_PROBES)
        self.assertEqual(result.status,'FINAL VERIFICATION FAILED')
        self.assertFalse(result.final_safe)

    def test_same_reported_fallback_is_fresh_but_incomplete(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if phase in ('search','verify-fallback') else 255)
        safe=ev(900,'search');selected=ev(1000,'search')
        safe.readback=dict(safe.readback,reported_exposure_us=960)
        result=p.bounded_verification(a,info,selected,'OK',ev,cache)
        self.assertEqual(rows[-1].phase,'verify-fallback')
        self.assertTrue(result.final_safe)
        self.assertFalse(result.search_complete)
        self.assertFalse(result.goal_reached)

    def test_same_reported_setting_can_have_opposite_safety(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if phase=='search' else 255)
        selected=ev(1000,'search');fresh=ev(1000,'verify',reuse=False)
        self.assertEqual(selected.readback['reported_exposure_us'],fresh.readback['reported_exposure_us'])
        self.assertTrue(selected.accepted);self.assertFalse(fresh.accepted)
        self.assertIsNot(selected.frame,fresh.frame)

    def test_max_quantized_bracket_does_not_claim_maximum(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if v<1005 else 255)
        result=p.optimize(a,p.build_rules(a),info,1000,None,ev,cache,readback_tracker=t)
        self.assertTrue(result.final_safe);self.assertTrue(result.quantization_limited)
        self.assertFalse(result.goal_reached);self.assertFalse(result.search_complete)
        self.assertEqual(result.termination_reason,'quantized_boundary_unresolved')
        self.assertTrue(rows[-1].phase.startswith('verify'))

    def test_max_dark_minimum_bright_seed_recovers_safe_interval(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:0 if v<500 else 128 if v<1500 else 255,quantum=1)
        result=p.optimize(a,p.build_rules(a),info,2000,None,ev,cache,readback_tracker=t)
        self.assertTrue(result.final_safe);self.assertEqual(result.status,'OK')
        self.assertEqual(result.selected.control_value,1499)

    def test_max_refinement_budget_preserves_safe_candidate(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if v<1500 else 255,quantum=1)
        with patch.object(p,'MAX_REFINEMENT_PROBES',1):
            result=p.optimize(a,p.build_rules(a),info,1000,None,ev,cache,readback_tracker=t)
        self.assertTrue(result.final_safe);self.assertFalse(result.search_complete)
        self.assertEqual(result.termination_reason,'refinement_budget_exhausted')
        self.assertEqual(result.best_safe_control,result.selected.control_value)

    def test_normal_numeric_search_preserves_oracle_measurements(self):
        # Independent oracle still covers all old algorithms; the real RPi path
        # changes only bounded final correction/outcome in numeric target mode.
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:min(254,v//8),target='127',quantum=1)
        result=p.optimize(a,p.build_rules(a),info,300,None,ev,cache,readback_tracker=t)
        expected,er=simulation(p,p.optimize,a,lambda v:[min(254,v//8)]*3)
        self.assertEqual([(m.control_value,m.phase) for m in rows],[(m.control_value,m.phase) for m in er])
        self.assertTrue(result.goal_reached);self.assertTrue(result.final_safe)

    def test_overexposed_long_seed_recovers_target_without_changing_normal_search(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:min(255,int(127.5*(v/19000)**.7)),
                                     target='127.5',lo=9,hi=1000000,quantum=18)
        result=p.optimize(a,p.build_rules(a),info,500000,500,ev,cache,readback_tracker=t)
        self.assertTrue(result.final_safe);self.assertTrue(result.goal_reached)
        self.assertEqual(result.status,'OK')
        recovery=[m for m in rows if m.phase=='target-recover']
        self.assertGreater(len(recovery),0);self.assertLessEqual(len(recovery),p.MAX_RECOVERY_PROBES)
        self.assertLessEqual(abs(result.selected.rgb_mean-127.5),1)

    def test_safe_recovery_has_finite_budget(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:0 if v<123456 else 255,
                                     target='127.5',lo=9,hi=1000000,quantum=18)
        result=p.optimize(a,p.build_rules(a),info,500000,500,ev,cache,readback_tracker=t)
        self.assertFalse(result.goal_reached)
        self.assertLessEqual(sum(m.phase=='target-recover' for m in rows),p.MAX_RECOVERY_PROBES)
        self.assertLessEqual(result.correction_attempts,p.MAX_CORRECTION_PROBES)

    def test_outcome_console_json_log_and_images_agree(self):
        a,info,t,cache,rows,ev=self.rig(lambda v,r,phase:128 if phase=='verify' else 255)
        result=p.bounded_verification(a,info,ev(1000,'search'),'NO SAFE EXPOSURE',ev,cache)
        a.no_figures=True;a.iso=150;a.gain=1.5;a.lens_position=.619
        md=[{'metadata':dict(ExposureTime=1000,AnalogueGain=1.499,DigitalGain=1.01,LensPosition=.619)}]
        with tempfile.TemporaryDirectory() as td:
            path=Path(td);p.save_results(path,a,result,rows,md,(0,0,20,20),p.build_rules(a),{})
            summary=json.loads((path/'autoexp-summary.json').read_text())
            for k,v in p.result_outcome(result).items():self.assertEqual(summary[k],v)
            self.assertIn(p.outcome_text(result),(path/'autoexp.log').read_text())
            self.assertEqual(summary['requested_iso'],150);self.assertEqual(summary['reported_digital_gain'],1.01)
            self.assertEqual(summary['requested_lens_position'],.619)
            self.assertTrue(np.array_equal(p.cv2.imread(str(path/'autoexp-img.png')),result.verification.frame))


class RpiControlInputs(unittest.TestCase):
    def test_recorded_frame_limit_rejection_stays_rejected_with_clear_error(self):
        row=json.loads((Path(__file__).parent/'fixtures/imx708-frame-limit-rejection.json').read_text())
        check=p.exposure_readback(row['requested_exposure_us'],row['reported_exposure_us'])
        self.assertFalse(check['exposure_readback_passed'])
        self.assertEqual(check['exposure_tolerance_us'],333.33)
        b=ExposureReadback().backend();b.args.lens_position=.6190172433853149
        b.gain=1.5;b.colour=p.float_gains(row['metadata']['ColourGains'])
        with patch.object(b,'capture',side_effect=[(np.zeros((20,20,3),np.uint8),row['metadata']),TimeoutError()]):
            with self.assertRaisesRegex(RuntimeError,'Measuring readback timeout: requested 33333 us; last reported 32876 us'):
                b.confirm(33333,'measurement',fence=row['confirmed_fence'])
        self.assertEqual(b.readbacks.observations,0)
        self.assertFalse(b.audit[-1]['accepted_readback'])

    def modules(self):
        import types
        return {'libcamera':types.SimpleNamespace(ColorSpace=types.SimpleNamespace(Sycc=lambda:'SYCC'),
                controls=types.SimpleNamespace(AfModeEnum=types.SimpleNamespace(Manual=0)))}

    def test_iso_gain_exclusion_and_range(self):
        with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):args('--iso','150','--gain','2')
        for bad in ('0','-1','nan','inf'):
            with self.assertRaises(ValueError):p.validate_args(args('--iso',bad))
        a=args('--iso','150');p.validate_args(a);self.assertEqual(a.gain,1.5)
        a=args('--iso','900','-e','.3','--width','20','--height','20');p.validate_args(a)
        with patch.dict(sys.modules,self.modules()),self.assertRaisesRegex(ValueError,'gain outside'):
            p.PiExposure(FullFake(),a).prepare()
        self.assertIsNone(args().gain)

    def test_manual_focus_support_limits_and_readback(self):
        class FocusCamera(FullFake):
            camera_controls=dict(FullFake.camera_controls,LensPosition=(0.,15.,1.),AfMode=(0,2,0))
            def wait(self,job,timeout):
                r=super().wait(job,timeout);r.md.update(LensPosition=.619,AfState=0);return r
        a=args('--lens-position','.619','-e','.3','--width','20','--height','20','--startup-s','0','--settle','0')
        camera=FocusCamera();backend=p.PiExposure(camera,a)
        with patch.dict(sys.modules,self.modules()):backend.prepare()
        backend.measure(300)
        self.assertTrue(all(c.get('LensPosition')==.619 and c.get('AfMode')==0 for c in camera.commands))
        self.assertEqual(backend.readbacks.observations,1)
        md=dict(ExposureTime=297,AnalogueGain=1.,ColourGains=(1.,1.),FrameDuration=5000,LensPosition=.619,AfState=0)
        self.assertTrue(backend.matches(md,300))
        for update in ({'LensPosition':1.},{'LensPosition':None},{'LensPosition':float('nan')},{'AfState':1}):
            self.assertFalse(backend.matches(dict(md,**update),300))
        a.lens_position=16
        with patch.dict(sys.modules,self.modules()),self.assertRaisesRegex(ValueError,'LensPosition outside'):
            p.PiExposure(FocusCamera(),a).prepare()

    def test_manual_focus_unsupported_and_default_unchanged(self):
        a=args('--lens-position','1')
        with patch.dict(sys.modules,self.modules()),self.assertRaisesRegex(ValueError,'unsupported'):
            p.PiExposure(FullFake(),a).prepare()
        b=CameraProtocol().backend();b.measure(300)
        self.assertTrue(all('AfMode' not in c and 'LensPosition' not in c for c in b.camera.commands))

    def test_tracker_only_completed_fresh_measurements(self):
        b=ExposureReadback().backend();b.measure(100000);b.measure(100001)
        self.assertEqual(b.readbacks.observations,2)
        self.assertTrue(b.last_readback['different_request_same_setting'])
        tracked=[r for r in b.audit if 'readback_progress' in r]
        self.assertEqual(len(tracked),2)
        self.assertTrue(all(r['phase']=='measurement' and r['accepted_readback'] and r['fence_provenance_passed'] for r in tracked))
        b.camera.inject_old=True
        with self.assertRaises(RuntimeError):b.measure(100002)
        self.assertEqual(b.readbacks.observations,2)

    def test_phase_labels_leave_audit_values_unchanged(self):
        self.assertEqual(p.display_phase('fence'),'Exposure transition')
        self.assertEqual(p.display_phase('measurement'),'Measuring')
        b=CameraProtocol().backend();b.measure(300)
        self.assertEqual({r['phase'] for r in b.audit},{'fence','measurement'})
        frame=np.zeros((20,20,3),np.uint8)
        with patch.object(p,'draw_preview_text') as draw,patch.object(p.cv2,'imshow'),patch.object(p.cv2,'waitKey',return_value=255):
            p.show_preview(frame,(0,0,20,20),exposure_ms=1,status='fence',target=127.5)
            self.assertIn('Exposure transition',draw.call_args.args[1][0])

if __name__=='__main__':unittest.main()
