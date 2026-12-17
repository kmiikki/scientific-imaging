"""CamPreview offline tests: real arrays/geometry, no physical camera or GUI."""
import argparse
from concurrent.futures import Future
from contextlib import ExitStack,redirect_stdout,redirect_stderr
from copy import deepcopy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock,patch
import numpy as np

ROOT=Path(__file__).resolve().parents[2]
APP=ROOT/'apps/capture/rpi/campreview-rpi.py'
spec=importlib.util.spec_from_file_location('rpi_preview_app',APP)
m=importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
import preview_backend as b
import preview_geometry as g
CAMS=[dict(num=7,key='hq',name='HQ',model='hq',id='sensor-A'),dict(num=3,key='af',name='AF',model='af',id='sensor-B')]
MODES=[dict(size=(640,480),bit_depth=10,fps=120.,crop_limits=(0,0,4000,3000)),
       dict(size=(2000,1500),bit_depth=10,fps=40.,crop_limits=(0,0,4000,3000)),
       dict(size=(4000,3000),bit_depth=12,fps=10.,crop_limits=(0,0,4000,3000)),
       dict(size=(1920,1080),bit_depth=10,fps=90.,crop_limits=(1000,750,2000,1500))]
LC=SimpleNamespace(controls=SimpleNamespace(AfModeEnum=SimpleNamespace(Manual=0,Auto=1,Continuous=2),AfStateEnum=SimpleNamespace(Idle=0,Scanning=1,Focused=2,Failed=3)))

class Request:
    def __init__(self,frame,metadata):
        self.frame,self.metadata=frame,metadata
        self.release=Mock()
    def make_array(self,name):
        assert name=='main'
        return self.frame
    def get_metadata(self):
        return self.metadata

class Fake:
    def __init__(self,af=False):
        self.sensor_modes=deepcopy(MODES)
        self.camera_controls={'ExposureTime':(100,2_000_000,20000),'FrameDurationLimits':(10000,3_000_000,33333),
            'AnalogueGain':(1.,8.,1.),'AwbEnable':(False,True,True),'ColourGains':(0.,32.,1.)}
        if af:
            self.camera_controls.update(AfMode=(0,2,0),LensPosition=(0.,15.,1.),AfTrigger=(0,1,0))
        self.controls={}
        self.history=[]
        self.started=False
        self.closed=False
        self.post_callback=None
        self.af_future=None
        self.af_signal=None
        self.sequence=0
        self.timestamp=time.monotonic_ns()+10_000_000_000
        self.cancel_all_and_flush=Mock(side_effect=self.cancel)
        self.stop=Mock(side_effect=lambda:setattr(self,'started',False))
        self.close=Mock(side_effect=lambda:setattr(self,'closed',True))
        self.requests=[]
    def create_preview_configuration(self,**kwargs):
        return deepcopy(kwargs)
    def configure(self,config):
        self.config=config
    def camera_configuration(self):
        return deepcopy(self.config)
    def set_controls(self,controls):
        self.history.append(deepcopy(controls));self.controls.update(controls)
    def start(self,**kwargs):
        self.started=True
    def cancel(self):
        if self.af_future is not None and not self.af_future.done():
            self.af_future.cancel()
    def autofocus_cycle(self,wait,signal_function):
        assert wait is False
        self.af_future=Future();self.af_signal=signal_function
        return self.af_future
    def wait(self,job,timeout):
        assert timeout==0, 'AF completion must not block'
        return job.result(timeout=timeout)
    def complete_af(self,success):
        self.af_future.set_result(success);self.af_signal(self.af_future)
    def emit(self,override=None,empty=False):
        self.sequence+=1
        w,h=self.config['main']['size']
        frame=np.full((h,w,3),self.sequence%255,np.uint8)
        metadata=dict(SensorTimestamp=self.timestamp+self.sequence*33_333_333,
            ExposureTime=self.controls.get('ExposureTime') or 20000,
            AnalogueGain=self.controls.get('AnalogueGain') or 2.,DigitalGain=1.,
            ColourGains=self.controls.get('ColourGains',(1.5,2.5)),LensPosition=self.controls.get('LensPosition',1.),
            AfState=0,ScalerCrop=(0,0,4000,3000),FrameDuration=33333,SensorTemperature=70.)
        if empty:metadata={}
        if override:metadata.update(override)
        req=Request(frame,metadata);self.requests.append(req)
        self.post_callback(req)
        return req

class Tests(unittest.TestCase):
    def setUp(self):
        self.stack=ExitStack();self.addCleanup(self.stack.close)
        self.tmp=Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        old=Path.cwd();os.chdir(self.tmp);self.addCleanup(os.chdir,old)
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(redirect_stderr(io.StringIO()))
        self.stack.enter_context(patch.dict(sys.modules,libcamera=LC))
        self.stack.enter_context(patch.object(m.rc,'_picamera_factory',side_effect=AssertionError('physical camera forbidden')))
        self.stack.enter_context(patch.object(m.rc.camera_rpi,'discover_cameras',side_effect=AssertionError('physical discovery forbidden')))
        self.stack.enter_context(patch.object(m.cv2,'namedWindow',side_effect=AssertionError('physical GUI forbidden')))
    def cap(self,af=False,settings=None,**kw):
        fake=Fake(af)
        cap=b.PreviewCapture(CAMS[int(af)],factory=lambda _:fake)
        self.addCleanup(cap.release)
        cap.configure(MODES[0],(64,48),settings or {},**kw)
        # Deterministic pump calls replace the worker in unit tests.
        fake.post_callback=cap.callback;fake.started=cap.started=True
        return cap,fake
    def emit(self,cap,fake,n=1,**kw):
        for _ in range(n):
            fake.emit(**kw);cap.pump()
        return cap.output.get()
    def test_cli(self):
        a=m.parse_args(['--camera','3','--width','640','--height','480','--focus-distance','inf','-e','20','-g','2'])
        self.assertEqual((a.camera,a.af_mode,a.focus_distance['lens_position']),(3,'manual',0.))
        self.assertEqual(m.parse_args(['--iso','150']).gain,1.5)
        self.assertEqual(m.parse_args(['--gain','1.5']).gain,1.5)
        for argv in (['--width','100'],['--fps','0'],['--min-fps','nan'],['--lens-position','-1'],
                     ['--af-mode','manual'],['--af-lock','--af-mode','auto'],['--rgain','1'],
                     ['--exposure','2','--auto-exposure'],['--rgain','1','--bgain','2','--auto-wb']):
            with self.subTest(argv=argv),self.assertRaises(SystemExit):m.parse_args(argv)
        for argv in (['--iso','0'],['--iso','nan'],['--iso','150','--gain','1.5']):
            with self.subTest(argv=argv),self.assertRaises(SystemExit):m.parse_args(argv)

    def test_iso_uses_camera_gain_limits_and_separate_readbacks(self):
        a=m.parse_args(['--iso','150','-e','20'])
        settings=m.configuration(a,CAMS[0])[0]
        self.assertEqual(settings['exposure']['analogue_gain'],1.5)
        fake=Fake()
        cap=b.PreviewCapture(CAMS[0],factory=lambda _:fake)
        self.addCleanup(cap.release)
        cap.configure(MODES[0],(64,48),settings)
        self.assertEqual(cap.fixed_gain,1.5)
        other=m.configuration(m.parse_args(['--iso','900']),CAMS[0])[0]
        rejected=b.PreviewCapture(CAMS[0],factory=lambda _:Fake())
        self.addCleanup(rejected.release)
        with self.assertRaises(m.rc.ROICameraError):
            rejected.configure(MODES[0],(64,48),other)
        fake.post_callback=cap.callback;cap.started=True
        packet=self.emit(cap,fake)
        lines=m.overlay(packet,g.View(),CAMS[0],dict(index=0,size=(64,48),fps=30))
        self.assertIn('Exposure readback 20.000 ms', str(lines))
        self.assertIn('Requested 20.000 ms', str(lines))
        self.assertIn('Analogue gain 1.50', str(lines))
        self.assertIn('Requested 1.50', str(lines))
        self.assertIn('Digital gain 1.000', str(lines))

    def test_normal_window_matches_roi_and_rotated_fov_aspect(self):
        from camera_shared.preview_panel import Desktop
        desktop = Desktop((1280,720),(1258,620))
        for size, expected in (((320,240),(827,620)), ((1280,720),(1100,619)), ((720,1280),(349,620))):
            layout = m.layout_for(size, desktop, m.DISPLAY_LIMIT, ())
            self.assertEqual(layout.canvas, expected)

    def test_highgui_tiny_initial_content_does_not_shrink_roi(self):
        from preview_deps import PreviewWindow
        win=PreviewWindow.__new__(PreviewWindow)
        win.name='fake';win.screen=(1920,1080);win.normal=(1067,800)
        win.fullscreen=False;win.minimum_image_size=(160,120)
        with patch.object(m.cv2,'getWindowImageRect',return_value=(0,0,98,28)):
            self.assertEqual(win.size(),(1067,800))
        with patch.object(m.cv2,'getWindowImageRect',return_value=(0,0,1050,780)):
            self.assertEqual(win.size(),(1050,780))
        del win.minimum_image_size
        with patch.object(m.cv2,'getWindowImageRect',return_value=(0,0,98,28)):
            self.assertEqual(win.size(),(98,28))  # Other users retain their existing behavior.
        win.fullscreen=True
        self.assertEqual(win.size(),(1920,1080))
    def test_camera_selection(self):
        self.assertEqual(m.choose_camera(CAMS,m.parse_args(['--camera','3']))['id'],'sensor-B')
        self.assertEqual(m.choose_camera(CAMS,m.parse_args(['-n','1']))['num'],7)
        with self.assertRaises(RuntimeError):m.choose_camera(CAMS,m.parse_args(['--camera','0']))
    def test_modes_default_not_largest_and_max(self):
        plan=b.select_mode(MODES)
        self.assertEqual(plan['index'],1)
        self.assertEqual(plan['size'],(1280,960))
        maximum=b.select_mode(MODES,maximum=True)
        self.assertEqual(maximum['index'],2);self.assertEqual(maximum['size'],(4000,3000))
        self.assertTrue(maximum['warnings'])
    def test_fps_fallback_and_strict(self):
        plan=b.select_mode(MODES,index=2,fps=60)
        self.assertEqual(plan['fps'],10);self.assertTrue(plan['warnings'])
        with self.assertRaises(ValueError):b.select_mode(MODES,index=2,strict=True)
        with self.assertRaises(ValueError):b.select_mode(MODES,index=99)
        with self.assertRaises(ValueError):b.select_mode(MODES,size=(5000,4000))
        with self.assertRaises(ValueError):b.select_mode(MODES,fps=15,strict=True)
    def test_custom_resolution_and_roi_minimum(self):
        plan=b.select_mode(MODES,size=(640,480),fps=60)
        self.assertEqual(plan['size'],(640,480));self.assertGreaterEqual(plan['mode']['fps'],60)
        plan=b.select_mode(MODES,centered=(1920,1080))
        self.assertGreaterEqual(plan['size'][0],1920)
    def test_first_frame_not_gated_by_settling(self):
        cap,fake=self.cap(af=True,exposure_ms=20,af_mode='manual',lens_position=15,rgain=1.5,bgain=2.5)
        packet=self.emit(cap,fake,override={'LensPosition':1.,'ExposureTime':1000,'ColourGains':(3.,4.)})
        self.assertIsNotNone(packet)
        self.assertEqual(packet['frame'][0,0,0],1)
        self.assertEqual(packet['record']['status']['LensPosition'],'SETTLING')
        self.assertFalse(packet['record']['af']['verified'])
        self.assertEqual(len(fake.requests),1)
    def test_missing_readback_does_not_gate_image(self):
        cap,fake=self.cap(exposure_ms=20)
        packet=self.emit(cap,fake,empty=True)
        self.assertIsNotNone(packet)
        self.assertFalse(packet['record']['verification']['checks'][0]['passed'])
        self.assertEqual(packet['record']['status']['ExposureTime'],'SETTLING')
    def test_callback_copy_and_borrowed_lifetime(self):
        cap,fake=self.cap()
        req=fake.emit();cap.pump()
        packet=cap.output.get();req.frame[:]=0
        self.assertEqual(packet['frame'][0,0,0],1)
        req.release.assert_not_called()
        self.assertFalse(hasattr(packet,'request'))
    def test_latest_slot_drops_backlog(self):
        cap,fake=self.cap()
        for _ in range(100):fake.emit()
        cap.pump();packet=cap.output.get()
        self.assertEqual(packet['frame'][0,0,0],100)
        self.assertEqual(cap.input.sequence,100)
        self.assertEqual(cap.output.sequence,1)
    def test_manual_endpoints_idle_and_late_confirmation(self):
        for target in (0.,15.):
            cap,fake=self.cap(af=True,af_mode='manual',lens_position=target)
            self.emit(cap,fake,15,override={'LensPosition':1.})
            packet=self.emit(cap,fake,3)
            self.assertTrue(packet['record']['af']['verified'])
            self.assertEqual(packet['metadata']['AfState'],0)
            self.assertEqual(cap.last_confirmed_focus,target)
            self.assertFalse(packet['record']['af']['optical_focus_verified'])
    def test_verification_revoked_on_later_change(self):
        cap,fake=self.cap(exposure_ms=20,gain=2)
        packet=self.emit(cap,fake,6)
        self.assertEqual(packet['record']['status']['ExposureTime'],'VERIFIED')
        packet=self.emit(cap,fake,override={'ExposureTime':10000})
        self.assertEqual(packet['record']['status']['ExposureTime'],'SETTLING')
        cap.deadlines['ExposureTime']=time.monotonic()-1
        packet=self.emit(cap,fake,override={'ExposureTime':10000})
        self.assertEqual(packet['record']['status']['ExposureTime'],'ERROR')
        packet=self.emit(cap,fake,3)
        self.assertEqual(packet['record']['status']['ExposureTime'],'VERIFIED')
    def test_stale_not_republished(self):
        cap,fake=self.cap()
        packet=self.emit(cap,fake)
        sequence=cap.output.sequence
        self.emit(cap,fake,override={'SensorTimestamp':packet['metadata']['SensorTimestamp']})
        self.assertEqual(cap.output.sequence,sequence)
    def test_auto_observational_manual_conditions_separate(self):
        cap,fake=self.cap(af=True,af_mode='manual',lens_position=0)
        packet=self.emit(cap,fake,6,override={'ExposureTime':30001,'AnalogueGain':5.,'ColourGains':(7.,8.)})
        self.assertTrue(packet['record']['af']['verified'])
        self.assertEqual(packet['record']['status']['ExposureTime'],'AUTO')
        self.assertEqual(packet['record']['status']['AnalogueGain'],'AUTO')
        self.assertEqual(packet['record']['status']['ColourGains'],'AUTO')
    def test_exposure_gain_limits_and_units(self):
        cap,fake=self.cap(exposure_ms=20,gain=2)
        self.assertEqual(fake.controls['ExposureTime'],20000)
        self.assertEqual(fake.controls['AnalogueGain'],2)
        cap.apply('exposure', (1000,))
        self.assertGreaterEqual(fake.controls['FrameDurationLimits'][1],1_000_000)
        with self.assertRaises(RuntimeError):cap.apply('exposure', (2500,))
        with self.assertRaises(RuntimeError):cap.apply('gain', (9,))
        cap.apply('exposure', (None,))
        self.assertTrue(fake.controls['AeEnable']);self.assertEqual(fake.controls['AnalogueGain'],0.)
    def test_independent_auto_and_manual_modes(self):
        cap, fake = self.cap(exposure_ms=20, gain=2)
        cap.controls.update(ExposureTimeMode=(0, 1, 0), AnalogueGainMode=(0, 1, 0))
        cap.apply('exposure', (None,))
        self.assertEqual(fake.controls['ExposureTimeMode'], 0)
        self.assertEqual(fake.controls['AnalogueGainMode'], 1)
        self.assertEqual(fake.controls['AnalogueGain'], 2.)
        cap.apply('gain', (None,))
        cap.apply('exposure', (25.,))
        self.assertEqual(fake.controls['ExposureTimeMode'], 1)
        self.assertEqual(fake.controls['ExposureTime'], 25000)
        self.assertEqual(fake.controls['AnalogueGainMode'], 0)
        self.assertIsNone(cap.expected_gain)
        cap.apply('gain', (1.5,))
        self.assertEqual(fake.controls['ExposureTime'], 25000)
        self.assertEqual(fake.controls['AnalogueGain'], 1.5)

    def test_strict_long_exposure_refused(self):
        cap,fake=self.cap();cap.strict=True
        with self.assertRaises(ValueError):cap.set_exposure(100)
    def test_wb_reuses_approved_readback(self):
        cap,fake=self.cap();cap.set_white_balance(False,1.5,2.5)
        packet=self.emit(cap,fake,6)
        self.assertTrue(packet['record']['white_balance']['verified'])
        packet=self.emit(cap,fake,override={'ColourGains':(1.6,2.5)})
        self.assertFalse(packet['record']['white_balance']['verified'])
        with self.assertRaises(RuntimeError):cap.set_white_balance(False,0,1)
        cap.set_white_balance(True);self.assertTrue(fake.controls['AwbEnable'])
    def test_af_lock_keeps_preview_live(self):
        cap,fake=self.cap(af=True)
        cap.set_focus('lock')
        self.emit(cap,fake,5,override={'AfState':1})
        self.assertEqual(cap.output.sequence,5)
        self.assertEqual(cap.focus_state['method'],'af-search')
        fake.complete_af(True)
        self.emit(cap,fake,override={'AfState':2,'LensPosition':.9704})
        self.assertEqual(fake.controls['AfMode'],0)
        self.assertEqual(fake.controls['LensPosition'],.9704)
        packet=self.emit(cap,fake,6)
        self.assertTrue(packet['record']['af']['verified'])
        self.assertTrue(packet['record']['af']['af_search_success'])
        self.assertEqual(m.rc._distance_label(packet['record']['af']['actual_nominal_distance']),'1.03 m')
    def test_af_failure_and_restore(self):
        cap,fake=self.cap(af=True,af_mode='manual',lens_position=0)
        self.emit(cap,fake,6)
        cap.set_focus('lock');fake.complete_af(False)
        packet=self.emit(cap,fake)
        self.assertEqual(packet['record']['status']['LensPosition'],'ERROR')
        cap.set_focus('restore');packet=self.emit(cap,fake,6)
        self.assertTrue(packet['record']['af']['verified']);self.assertEqual(cap.focus_target,0)
        self.assertFalse(fake.closed)
    def test_af_timeout_does_not_stop_frames(self):
        cap,fake=self.cap(af=True);cap.set_focus('lock');cap.af_deadline=time.monotonic()-1
        packet=self.emit(cap,fake)
        self.assertIn('timeout',packet['record']['focus_error'])
        self.assertFalse(fake.closed)
        self.assertFalse(packet['record']['af']['verified'])
    def test_focus_distance_and_no_af(self):
        for value in ('75mm','7.5cm','0.075m',' 7,5 CM '):
            distance=m.rc._parse_focus_distance(value)
            cap,fake=self.cap(af=True);cap.set_focus('distance',distance=distance)
            self.assertAlmostEqual(fake.controls['LensPosition'],13.333333333)
        cap,fake=self.cap(af=True);cap.set_focus('distance',distance=m.rc._parse_focus_distance('inf'))
        self.assertEqual(fake.controls['LensPosition'],0.)
        with self.assertRaises(RuntimeError):cap.set_focus('value',16)
        with self.assertRaises(RuntimeError):self.cap(af=False,af_mode='auto')
    def test_roi_priority_and_schema(self):
        data=m.rc.roi_common.create_roi(640,480,100,100,200,200)
        (self.tmp/'roi.json').write_text(json.dumps(data))
        args=m.parse_args(['--mode','0','--roi-width','9999','--roi-height','9999'])
        settings,sources,actual,reference,centered,warnings=m.configuration(args,CAMS[0])
        self.assertEqual(actual,data);self.assertIsNone(centered);self.assertTrue(warnings)
        args=m.parse_args(['--fov','--mode','999','--roi','missing.json'])
        self.assertIsNone(m.configuration(args,CAMS[0])[2])
    def test_centered_modes_and_default_fov(self):
        self.assertEqual(g.centered_bounds((640,480),(320,240)),(160,120,320,240))
        self.assertEqual(g.centered_bounds((640,480),None),(0,0,640,480))
        self.assertEqual(len(g.ROI_MODES),7)
        with self.assertRaises(ValueError):g.centered_bounds((100,100),(320,240))
        with self.assertRaises(ValueError):m.configuration(m.parse_args(['-m','8']),CAMS[0])
    def test_roi_reference_scalercrop_mapping(self):
        data=m.rc.roi_common.create_roi(400,300,100,75,100,100)
        bounds=g.map_roi(data,(200,150),(1000,750,2000,1500),(0,0,4000,3000))
        self.assertEqual(bounds,(0,0,100,100))
        with self.assertRaisesRegex(ValueError,'outside'):
            g.map_roi(data,(200,150),(2000,750,2000,1500),(0,0,4000,3000))
    def test_unknown_reference_refuses_cropped_sensor(self):
        data=m.rc.roi_common.create_roi(640,480,100,100,200,200)
        with self.assertRaisesRegex(ValueError,'unknown'):
            g.map_roi(data,(640,480),(1000,750,2000,1500),None,(0,0,4000,3000))
        self.assertEqual(g.map_roi(data,(320,240),(0,0,4000,3000),None,(0,0,4000,3000)),(50,50,100,100))
    def test_roi_sidecar_and_mismatch(self):
        data=m.rc.roi_common.create_roi(640,480,100,100,200,200)
        path=self.tmp/'roi.json';path.write_text(json.dumps(data))
        side={'image':data['image'],'capture':{'frame_metadata':{'ScalerCrop':[0,0,4000,3000]}}}
        (self.tmp/'roi-camera-metadata.json').write_text(json.dumps(side))
        result=m.configuration(m.parse_args(['--roi',str(path)]),CAMS[0])
        self.assertEqual(result[3],(0,0,4000,3000))
        side['image']={};(self.tmp/'roi-camera-metadata.json').write_text(json.dumps(side))
        with self.assertRaises(ValueError):m.configuration(m.parse_args(['--roi',str(path)]),CAMS[0])
    def test_roi_fov_zoom_rotate_does_not_change_bounds(self):
        frame=np.arange(48*64*3,dtype=np.uint8).reshape(48,64,3)
        packet=dict(frame=frame,metadata={})
        view=g.View();bounds=(10,8,20,16)
        for rotation in (0,90,180,270):
            view.rotate=rotation
            for roi_view in (True,False):
                view.roi_view=roi_view
                for _ in range(6):
                    view.zoom((47,20),(64,48))
                    output=view.render(packet,bounds,(64,48))
                    self.assertEqual(output.shape,(48,64,3))
        self.assertEqual(bounds,(10,8,20,16))
        view=g.View();view.zoom((48,24),(64,48));self.assertGreater(view.center[0],.5)
    def test_gray_inverse_rotation(self):
        frame=np.zeros((12,16,3),np.uint8);frame[:6,:8]=[20,40,80]
        view=g.View(90,True,True)
        output=view.render(dict(frame=frame),(0,0,16,12),(12,16))
        expected=m.cv2.bitwise_not(m.cv2.cvtColor(m.cv2.rotate(frame,m.cv2.ROTATE_90_CLOCKWISE),m.cv2.COLOR_BGR2GRAY))
        self.assertTrue(np.array_equal(output[:,:,0],expected))
    def test_freeze_keeps_frame_metadata_pair_and_stream_running(self):
        cap,fake=self.cap();first=self.emit(cap,fake)
        view=g.View();view.toggle_freeze(first)
        latest=self.emit(cap,fake,10)
        self.assertEqual(view.frozen['frame'][0,0,0],1)
        self.assertEqual(view.frozen['metadata'],first['metadata'])
        self.assertEqual(latest['frame'][0,0,0],11)
        self.assertTrue(fake.started)
        view.toggle_freeze(latest);self.assertIsNone(view.frozen)
    def test_menu_invalid_inputs_and_zero(self):
        cap,fake=self.cap(af=True)
        answers=iter(['bad','distance','-5mm','75mm'])
        command=m.menu_command('a',cap.controls,True,None,lambda _:next(answers))
        self.assertEqual(command[0],'focus');self.assertAlmostEqual(command[1][1]['lens_position'],1/.075)
        answers=iter(['value','0'])
        self.assertEqual(m.menu_command('a',cap.controls,True,None,lambda _:next(answers)),('focus',('value',0.)))
        requested = {'ExposureTime': {'value': 20000}, 'AnalogueGain': {'value': 2.0}}
        self.assertEqual(m.menu_command('e', cap.controls, False, None, lambda _: '', requested=requested),
                         ('exposure', (20.,)))
        self.assertEqual(m.menu_command('b', cap.controls, False, None, lambda _: '', requested=requested),
                         ('gain', (2.,)))
        self.assertIsNone(m.menu_command('b', cap.controls, False, None, lambda _: 'cancel'))
        answers=iter(['manual','1.5','2.5'])
        self.assertEqual(m.menu_command('w',cap.controls,False,None,lambda _:next(answers)),('wb',(False,1.5,2.5)))
    def test_async_command_failure_nonfatal(self):
        cap,fake=self.cap(af=True)
        future=cap.submit('focus','raw',99);cap.pump()
        with self.assertRaises(RuntimeError):future.result()
        self.assertFalse(fake.closed)
        future=cap.submit('focus','raw',0);cap.pump();self.assertTrue(future.result())
        self.assertTrue(self.emit(cap,fake,6)['record']['af']['verified'])
    def test_measured_fps_from_timestamps_not_mode(self):
        cap,fake=self.cap();packet=self.emit(cap,fake,10)
        self.assertAlmostEqual(packet['record']['measured_fps'],30.,places=4)
        self.assertNotEqual(packet['record']['measured_fps'],MODES[0]['fps'])
    def test_temperature_threshold_is_diagnostic(self):
        cap,fake=self.cap();cap.temperature_warn=65
        packet=self.emit(cap,fake)
        self.assertTrue(packet['record']['temperature']['warning'])
        self.assertIn('not ambient',packet['record']['temperature']['threshold_kind'])
    def test_release_is_idempotent(self):
        cap,fake=self.cap(af=True);cap.set_focus('lock')
        cap.release();cap.release()
        fake.close.assert_called_once();fake.stop.assert_called_once()
        self.assertIsNone(fake.post_callback)
    def test_configuration_inheritance_cli_precedence(self):
        data=m.common.create_config('rpi',defaults={'exposure':{'auto':False,'exposure_ms':10},'white_balance':{'auto':True}},cameras={'hq':{'exposure':{'exposure_ms':15}}})
        (self.tmp/'rpicam.json').write_text(json.dumps(data))
        child=self.tmp/'child';child.mkdir();os.chdir(child)
        settings=m.configuration(m.parse_args(['-e','25']),CAMS[0])[0]
        self.assertEqual(settings['exposure']['exposure_ms'],25)
        settings=m.configuration(m.parse_args(['--auto-exposure']),CAMS[0])[0]
        self.assertTrue(settings['exposure']['auto'])
    def test_help_without_picamera_and_foreign_cwd(self):
        script="import sys,runpy;sys.modules['picamera2']=None;sys.modules['libcamera']=None;sys.argv=[%r,'--help'];runpy.run_path(%r,run_name='__main__')"%(str(APP),str(APP))
        result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('--strict-min-fps',result.stdout)
    def test_gui_first_frame_before_verification_and_release(self):
        fake=Fake(True)
        window=SimpleNamespace(name='fake',size=lambda:(160,120),show=Mock(),is_closed=lambda:False,close=Mock(),toggle_fullscreen=Mock())
        ticks=0
        def key(delay):
            nonlocal ticks
            ticks+=1
            fake.emit({'LensPosition':1.})
            time.sleep(.004)
            if window.show.call_count:
                return ord('q')
            if ticks>100:raise AssertionError('first image blocked by readback')
            return -1
        args=m.parse_args(['--camera','3','--width','64','--height','48','--lens-position','15'])
        with patch.object(m.cv2,'setMouseCallback'),patch.object(m.cv2,'waitKey',side_effect=key):
            result=m.run(args,factory=lambda _:fake,cameras=CAMS,window_factory=lambda *a,**k:window)
        self.assertEqual(result,0)
        self.assertLess(ticks,10)
        self.assertIn('SETTLING',str(window.show.call_args_list))
        fake.close.assert_called_once();window.close.assert_called_once()
        self.assertFalse(list(self.tmp.iterdir()),'preview must not create image/session files')

    def test_pre_control_frames_display_but_never_verify(self):
        cap,fake=self.cap(af=True,af_mode='manual',lens_position=0)
        cap.flush=fake.timestamp+100_000_000_000
        packet=self.emit(cap,fake,18)
        self.assertIsNotNone(packet)
        self.assertFalse(packet['record']['af']['verified'])
        checks=packet['record']['verification']['checks']
        self.assertFalse(next(c for c in checks if c['name']=='ExposureStartAfterControls')['passed'])

    def test_callback_invalid_shape_reported_without_releasing_borrow(self):
        cap,fake=self.cap()
        req=Request(np.zeros((1,1,3),np.uint8),{})
        cap.callback(req)
        self.assertIn('geometry',cap.error)
        req.release.assert_not_called()

    def test_roi_sidecar_other_camera_rejected(self):
        data=m.rc.roi_common.create_roi(640,480,100,100,200,200)
        (self.tmp/'roi.json').write_text(json.dumps(data))
        side={'image':data['image'],'capture':{'camera':{'id':'another-camera'},'frame_metadata':{'ScalerCrop':[0,0,4000,3000]}}}
        (self.tmp/'roi-camera-metadata.json').write_text(json.dumps(side))
        with self.assertRaisesRegex(ValueError,'different camera'):
            m.configuration(m.parse_args([]),CAMS[0])

    def test_frame_duration_camera_limit_fallback(self):
        fake=Fake();fake.camera_controls['FrameDurationLimits']=(50000,3_000_000,50000)
        cap=b.PreviewCapture(CAMS[0],factory=lambda _:fake,fps=60)
        self.addCleanup(cap.release)
        cap.configure(MODES[0],(64,48),{})
        self.assertEqual(cap.target_fps,20)
        self.assertTrue(cap.events)

    def test_gui_shortcuts_do_not_write_controls_and_freeze_drains_stream(self):
        fake=Fake()
        window=SimpleNamespace(name='fake',size=lambda:(160,120),show=Mock(),is_closed=lambda:False,close=Mock(),toggle_fullscreen=Mock())
        keys=iter([ord('p'),32,ord('r'),ord('g'),ord('i'),ord('z'),ord('f'),ord('f'),ord('t'),ord('p'),ord('q')])
        baseline=None
        def key(delay):
            nonlocal baseline
            fake.emit();time.sleep(.005)
            if window.show.call_count==0:return -1
            if baseline is None:baseline=deepcopy(fake.history)
            return next(keys)
        args=m.parse_args(['--camera','7','--width','640','--height','480','-m','0'])
        with patch.object(m.cv2,'setMouseCallback') as callback,patch.object(m.cv2,'waitKey',side_effect=key):
            self.assertEqual(m.run(args,factory=lambda _:fake,cameras=CAMS,window_factory=lambda *a,**k:window),0)
        self.assertEqual(fake.history,baseline)
        self.assertGreater(len(fake.requests),10)
        window.toggle_fullscreen.assert_called();self.assertEqual(callback.call_count,3)
        self.assertIn('FROZEN',str(window.show.call_args_list))
        self.assertIn('LIVE controls',str(window.show.call_args_list))

    def test_quit_cancels_idle_terminal_menu(self):
        fake=Fake()
        window=SimpleNamespace(name='fake',size=lambda:(160,120),show=Mock(),is_closed=lambda:False,close=Mock(),toggle_fullscreen=Mock())
        read_fd,write_fd=os.pipe()
        reader=os.fdopen(read_fd)
        self.addCleanup(reader.close);self.addCleanup(os.close,write_fd)
        stdin=SimpleNamespace(isatty=lambda:True,fileno=reader.fileno,readline=reader.readline)
        ticks=0
        def key(delay):
            nonlocal ticks
            ticks+=1;fake.emit();time.sleep(.01)
            if ticks==3:return ord('w')
            if ticks==10:return ord('q')
            return -1
        args=m.parse_args(['--camera','7','--width','64','--height','48'])
        with patch.object(m.cv2,'setMouseCallback'),patch.object(m.cv2,'waitKey',side_effect=key),patch.object(sys,'stdin',stdin):
            started=time.monotonic()
            self.assertEqual(m.run(args,factory=lambda _:fake,cameras=CAMS,window_factory=lambda *a,**k:window),0)
        self.assertLess(time.monotonic()-started,1.5)
        self.assertFalse(any(t.name=='rpi-preview-terminal' and t.is_alive() for t in threading.enumerate()))
        self.assertGreater(window.show.call_count,5)
        fake.close.assert_called_once()

    def test_ctrl_c_and_failed_start_release(self):
        for start_error in (False,True):
            fake=Fake()
            if start_error:fake.start=Mock(side_effect=RuntimeError('start failed'))
            window=SimpleNamespace(name='fake',size=lambda:(160,120),show=Mock(),is_closed=lambda:False,close=Mock())
            args=m.parse_args(['--camera','7','--width','64','--height','48'])
            with patch.object(m.cv2,'setMouseCallback'),patch.object(m.cv2,'waitKey',side_effect=KeyboardInterrupt):
                with self.assertRaises(RuntimeError if start_error else KeyboardInterrupt):
                    m.run(args,factory=lambda _:fake,cameras=CAMS,window_factory=lambda *a,**k:window)
            fake.close.assert_called_once();window.close.assert_called_once()

    def test_gui_window_close_releases(self):
        fake=Fake()
        window=SimpleNamespace(name='fake',size=lambda:(160,120),show=Mock(),is_closed=lambda:True,close=Mock())
        with patch.object(m.cv2,'setMouseCallback'),patch.object(m.cv2,'waitKey',return_value=-1):
            self.assertEqual(m.run(m.parse_args(['--camera','7']),factory=lambda _:fake,cameras=CAMS,window_factory=lambda *a,**k:window),0)
        fake.close.assert_called_once()

    def test_per_stream_scalercrops_takes_precedence(self):
        metadata={'ScalerCrop':(0,0,4000,3000),'ScalerCrops':[(1000,750,2000,1500),(0,0,4000,3000)]}
        self.assertEqual(g.main_crop(metadata),(1000,750,2000,1500))
        data=m.rc.roi_common.create_roi(400,300,100,75,100,100)
        self.assertEqual(g.map_roi(data,(200,150),g.main_crop(metadata),(0,0,4000,3000)),(0,0,100,100))
        with self.assertRaises(ValueError):g.main_crop({'ScalerCrops':[],'ScalerCrop':(0,0,4000,3000)})

    def test_roi_sidecar_per_stream_crop(self):
        data=m.rc.roi_common.create_roi(640,480,100,100,200,200)
        (self.tmp/'roi.json').write_text(json.dumps(data))
        side={'image':data['image'],'capture':{'frame_metadata':{'ScalerCrop':[0,0,4000,3000],'ScalerCrops':[[1000,750,2000,1500]]}}}
        (self.tmp/'roi-camera-metadata.json').write_text(json.dumps(side))
        self.assertEqual(m.configuration(m.parse_args([]),CAMS[0])[3],(1000,750,2000,1500))

    def test_long_exposure_budget_covers_warmup_and_confirmations(self):
        cap,fake=self.cap(exposure_ms=2000)
        cap.epoch=time.monotonic()-20
        packet=self.emit(cap,fake,override={'FrameDuration':2_000_000})
        self.assertEqual(packet['record']['status']['ExposureTime'],'SETTLING')
        packet=self.emit(cap,fake,5,override={'FrameDuration':2_000_000})
        self.assertEqual(packet['record']['status']['ExposureTime'],'VERIFIED')

if __name__=='__main__':
    unittest.main(verbosity=2)
