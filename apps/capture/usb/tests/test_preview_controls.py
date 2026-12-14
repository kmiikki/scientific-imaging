"""Display-only controls, effective status and capture invariants; no hardware."""
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import time
import unittest
from unittest.mock import Mock,patch
import numpy as np

from camera_shared import preview_controls as ui
from camera_shared.preview import Preview
from camera_shared.camera_preview import PreviewWindow
from camera_shared.roi_common import create_roi
from tlcam.events import parse_command
from tlcam.live import LiveControl
from tlcam.scheduler import Scheduler
from tlcam.config import DEFAULTS,resolve
from tlcam.final_settings import FinalChanges
from tlcam.cli import parser as tlparser,overrides
from vrecorder.session import Session,arguments
from vrecorder.session_cli import parser,configure,preview_command,display_status
from vrecorder.preview import display_due,gui_worker,LatestFrame,GuiStop
from vrecorder.spatial import Spatial,SharedView
from test_config_foundation import Fixture,working

ROOT=Path(__file__).resolve().parents[1]
def settings(roi=True):
    s=deepcopy(DEFAULTS)
    s['camera']['settings']={'resolution':dict(width=160,height=100),'stream':dict(fourcc='MJPG',fps=120),'exposure':dict(auto=True,gain=4),'white_balance':dict(auto=True),'transforms':dict(rotate=0)}
    if roi:s['roi']=create_roi(160,100,20,10,80,60,arbitrary_dimensions=True,adjustment='none')
    return s


class ValueTests(unittest.TestCase):
    def test_width_bounds(self):
        for n in (64,640,960,1280,3840):self.assertEqual(ui.width(n),n)
        for n in (True,63,3841,640.5,'nan',None):
            with self.subTest(n=n),self.assertRaises(ValueError):ui.width(n)
    def test_fps_bounds(self):
        for n in (1,2,5,10,15,30,2.5):self.assertEqual(ui.rate(n),n)
        for n in (True,0,31,'nan','inf',None):
            with self.subTest(n=n),self.assertRaises(ValueError):ui.rate(n)
    def test_width_independent_rate(self):self.assertEqual(ui.dimensions(1920,1200,1280),(1280,800));self.assertEqual(ui.rate(5),5)
    def test_height_cap(self):
        with self.assertRaisesRegex(ValueError,'2160'):ui.dimensions(100,200,1280)
    def test_aspect_ties_even(self):self.assertEqual(ui.dimensions(128,65,64),(64,32))
    def test_unavailable_view_rejected(self):
        with self.assertRaisesRegex(ValueError,'ROI unavailable'):ui.view('roi',False)
        self.assertEqual(ui.view('fov',False),'fov')
    def test_fake_clock_throttle(self):
        self.assertFalse(display_due(.19,0,5));self.assertTrue(display_due(.2,0,5));self.assertTrue(display_due(10,0,5))
    def test_normal_and_verbose(self):
        blocks={'SOURCE':dict(mode='100x80'),'PREVIEW':dict(enabled=False)}
        provenance=dict(files=[dict(role='video',path='/a/video.json')],roi=dict(status='NOT_FOUND'))
        self.assertNotIn('/a/',ui.render(blocks,provenance=provenance))
        text=ui.render(blocks,verbose=True,provenance=provenance)
        for term in ('SOURCE','PREVIEW','video.json','NOT_FOUND'):self.assertIn(term,text)


class ConfigTests(Fixture):
    def test_tl_preview_inheritance(self):
        self.tl(self.gp/'tlcam.json',dict(preview=dict(enabled=False,width=640,fps=5,view='follow')))
        self.tl(self.p/'tlcam.json',dict(preview=dict(width=960)))
        self.tl(self.wd/'tlcam.json',dict(preview=dict(fps=10)))
        s=resolve(cwd=self.wd,check_output=False).settings['preview']
        self.assertEqual(s,dict(enabled=False,width=960,max_fps=10,view='follow'))
    def test_tl_cli_override(self):
        self.tl(self.wd/'tlcam.json',dict(preview=dict(enabled=False,width=960,fps=10)))
        a=tlparser().parse_args(['--preview','--preview-width','1280','--preview-fps','5','--preview-view','fov'])
        s=resolve(cwd=self.wd,overrides=overrides(a),check_output=False).settings['preview']
        self.assertEqual(s,dict(enabled=True,width=1280,max_fps=5,view='fov'))
    def test_tl_invalid_config(self):
        for p in (dict(fps=0),dict(fps=31),dict(width=63),dict(width=True),dict(view='wrong')):
            self.tl(self.wd/'tlcam.json',dict(preview=p))
            with self.subTest(p=p),self.assertRaises(ValueError):resolve(cwd=self.wd,check_output=False)
    def test_tl_legacy_rate_preserved(self):
        self.tl(self.wd/'tlcam.json',dict(preview=dict(max_fps=.5)))
        self.assertEqual(resolve(cwd=self.wd,check_output=False).settings['preview']['max_fps'],.5)
    def test_tl_roi_missing(self):
        self.tl(self.wd/'tlcam.json',dict(preview=dict(view='roi'),camera=dict(settings=dict(resolution=dict(width=100,height=80)))))
        r=resolve(cwd=self.wd,check_output=False)
        self.assertEqual(r.settings['preview']['view'],'fov');self.assertTrue(any('ROI unavailable' in s for s in r.warnings))
    def test_tl_relative_roi(self):
        self.roi(self.wd/'roi.json',relative=True)
        self.tl(self.wd/'tlcam.json',dict(camera=dict(settings=dict(resolution=dict(width=200,height=160))),preview=dict(view='roi')))
        r=resolve(cwd=self.wd,check_output=False)
        self.assertEqual(r.roi_status['status'],'RELATIVE_RESOLVED');self.assertEqual(r.settings['preview']['view'],'roi')
    def test_video_cli_override_and_alias(self):
        self.video(self.wd/'video.json',dict(preview=dict(enabled=False,width=960,fps=15,view='follow')))
        with working(self.wd):
            a,d=configure(parser().parse_args(['--synthetic','--preview','on','--preview-width','1280','--preview-fps','5','--preview-view','fov']))
        self.assertTrue(a.preview);self.assertEqual((a.preview_width,a.preview_fps,a.preview_mode),(1280,5,'fov'))
    def test_video_invalid_config(self):
        from vrecorder.video_config import load
        for p in (dict(fps=20),dict(width=63),dict(view='wrong'),dict(enabled=1)):
            self.video(self.wd/'video.json',dict(preview=p))
            with self.subTest(p=p),self.assertRaises(ValueError):load(cwd=self.wd)
    def test_video_inherited_preview(self):
        self.video(self.gp/'video.json',dict(preview=dict(enabled=False,fps=5,width=640,view='follow')))
        self.video(self.p/'video.json',dict(preview=dict(width=960)))
        self.video(self.wd/'video.json',dict(preview=dict(fps=10)))
        with working(self.wd):a,d=configure(parser().parse_args(['--synthetic']))
        self.assertFalse(a.preview);self.assertEqual((a.preview_width,a.preview_fps),(960,10))
    def test_video_roi_unavailable_visible(self):
        with working(self.wd),patch('sys.stdout',new_callable=io.StringIO) as out:
            a,_=configure(parser().parse_args(['--synthetic','--preview-view','roi']))
        self.assertEqual(a.preview_mode,'fov');self.assertIn('ROI unavailable',out.getvalue())


class StillPreviewTests(unittest.TestCase):
    def setUp(self):self.s=settings();self.p=Preview(False,2,width=640)
    def test_follow_and_independent_views(self):
        for v,e in [('follow','roi'),('fov','fov'),('roi','roi')]:
            self.p.configure_display(view=v,settings=self.s);self.assertEqual(self.p.display_status(self.s)['effective_view'],e)
        self.assertIsNotNone(self.s['roi'])
    def test_no_roi_keeps_prior(self):
        self.p.configure_display(view='fov',settings=self.s)
        with self.assertRaises(ValueError):self.p.configure_display(view='roi',settings=settings(False))
        self.assertEqual(self.p.view,'fov')
    def test_pixels_exact_and_source_unchanged(self):
        raw=np.arange(100*160*3,dtype=np.uint8).reshape(100,160,3);before=raw.copy()
        self.p.raw=raw;self.p.frame_settings=(self.s['roi'],{},{});image=self.p._view()
        self.assertEqual(image.shape,(60,80,3));np.testing.assert_array_equal(image[0,0],raw[10,20]);np.testing.assert_array_equal(image[-1,-1],raw[69,99]);np.testing.assert_array_equal(raw,before)
    def test_width_and_rate_no_geometry_mutation(self):
        before=deepcopy(self.s);self.p.configure_display(width=1280,fps=5,settings=self.s)
        self.assertEqual(self.s,before);self.assertEqual((self.p.display_width,self.p.fps),(1280,5))
    def test_invalid_atomic(self):
        with self.assertRaises(ValueError):self.p.configure_display(width=3840,fps=5,settings=self.s)
        self.assertEqual((self.p.display_width,self.p.fps),(640,2))
    def test_throttle_before_crop(self):
        self.p.enabled=True;self.p.last=0
        with patch.object(self.p,'_view') as crop,patch.object(self.p,'show'):
            self.p.show_raw(np.zeros((100,160,3),np.uint8),.1,self.s)
        crop.assert_not_called()
    def test_aspect_resize(self):
        self.p.window='fake';image=np.zeros((60,80,3),np.uint8)
        with patch('cv2.imshow') as show:self.p._display(image)
        self.assertEqual(show.call_args.args[1].shape,(480,640,3))
    def test_window_direct_width(self):
        p=PreviewWindow.__new__(PreviewWindow);p.display_width=1280;p.name='fake'
        with patch('cv2.imshow') as show:p.show(np.zeros((100,160,3),np.uint8))
        self.assertEqual(show.call_args.args[1].shape,(800,1280,3))

    def test_window_tiny_report_opt_in_preserves_usb_default(self):
        p=PreviewWindow.__new__(PreviewWindow)
        p.name='fake';p.fullscreen=False;p.screen=(1920,1080);p.normal=(1067,800)
        with patch('cv2.getWindowImageRect',return_value=(0,0,98,28)):
            self.assertEqual(p.size(),(98,28))
            p.minimum_image_size=(160,120)
            self.assertEqual(p.size(),(1067,800))
        with patch('cv2.getWindowImageRect',return_value=(0,0,900,675)):
            self.assertEqual(p.size(),(900,675))


class TlLiveTests(unittest.TestCase):
    def setUp(self):
        self.s=settings();self.m=Scheduler(10);self.p=Preview(False,2,width=640)
        self.storage=Mock();self.storage.o=deepcopy(DEFAULTS['output']);self.storage.last_values={};self.storage.document={};self.storage.final_changes=FinalChanges()
        self.terminal=Mock();self.clock=Mock();self.clock.now.return_value=0
        self.live=LiveControl(self.m,self.storage,self.terminal,self.p,self.s,self.clock)
    def test_grammar(self):
        for text in ('preview on','preview off','preview fps 5','preview width 1280','preview view follow','preview view fov','preview view roi','preview status','status','status verbose'):
            self.assertIsNotNone(parse_command(text))
    def test_invalid_grammar(self):
        for text in ('preview fps nan','preview fps 0','preview width 63','preview width 64.5','preview view wrong','status more','preview on more'):
            with self.subTest(text=text),self.assertRaises(ValueError):parse_command(text)
    def test_all_display_commands_preserve_scheduler(self):
        before=deepcopy({k:v for k,v in self.m.__dict__.items() if k!="failures"})
        for text in ('preview on','preview fps 5','preview width 960','preview view roi','preview view fov','preview view follow','preview off'):
            self.live.apply(parse_command(text))
        self.assertEqual({k:v for k,v in self.m.__dict__.items() if k!="failures"},before);self.assertFalse(self.p.enabled);self.assertEqual(self.p.fps,5)
    def test_missing_roi_reports_and_preserves(self):
        self.s['roi']=None;self.live.apply(parse_command('preview view roi'))
        self.assertEqual(self.p.view,'follow');self.assertTrue(any('ROI unavailable' in str(x) for x in self.terminal.emit.call_args_list))
    def test_status_semantic_blocks(self):
        text=self.live.display_summary()
        for block in ('SOURCE','PREVIEW','SAVING','MOTION','PROGRAM','roi_available'):self.assertIn(block,text)
    def test_canonical_motion_unchanged(self):
        self.live.program=SimpleNamespace(status=lambda:dict(state='PAUSED',phase_id='wait',phase_generation=4,capture=False),motion=SimpleNamespace(resources={},binding=None))
        before=deepcopy({k:v for k,v in self.m.__dict__.items() if k!="failures"})
        self.live.apply(parse_command('preview fps 5'));self.live.apply(parse_command('preview view fov'))
        self.assertEqual({k:v for k,v in self.m.__dict__.items() if k!="failures"},before);self.assertEqual(self.live.program.status()['phase_generation'],4)
    def test_readonly_status_no_grid_mutation(self):
        before=deepcopy({k:v for k,v in self.m.__dict__.items() if k!="failures"});self.live.apply(parse_command('status verbose'));self.live.apply(parse_command('preview status'))
        self.assertEqual({k:v for k,v in self.m.__dict__.items() if k!="failures"},before)
    def test_preview_preferences_replay(self):
        self.live.apply(parse_command('preview fps 5'));self.live.apply(parse_command('preview width 960'))
        self.assertEqual(self.s['preview']['max_fps'],5);self.assertEqual(self.s['preview']['width'],960)


class DirectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec=importlib.util.spec_from_file_location('direct_ui',ROOT/'camera-usb.py');cls.direct=importlib.util.module_from_spec(spec);spec.loader.exec_module(cls.direct)
    def test_cli_independent_source_fps(self):
        a=self.direct.parser().parse_args(['--fps','120','--preview-fps','5','--preview-width','1280','--preview-view','fov'])
        self.assertEqual((a.fps,a.preview_fps,a.preview_width),(120,5,1280))
    def test_direct_roi_missing(self):
        a=self.direct.parser().parse_args(['--preview-view','roi']);report=Mock()
        result=self.direct.preview_options(a,settings(False)['camera']['settings'],None,report)
        self.assertEqual(result['view'],'fov');self.assertIn('ROI unavailable',report.write.call_args.args[0])
    def test_direct_roi_exact_and_display_only(self):
        s=settings();before=deepcopy(s);a=self.direct.parser().parse_args(['--preview-width','1280','--preview-fps','5'])
        result=self.direct.preview_options(a,s['camera']['settings'],s['roi'],Mock())
        self.assertEqual(result,dict(width=1280,fps=5,view='follow'));self.assertEqual(s,before)
        raw=np.arange(100*160*3,dtype=np.uint8).reshape(100,160,3)
        image=self.direct.display_image(raw,s['camera']['settings'],(20,10,80,60),True)
        np.testing.assert_array_equal(image[0,0],raw[10,20]);self.assertEqual(image.shape,(60,80,3))
    def test_direct_summary(self):
        text=self.direct.ui_summary(dict(name='Test'),(160,100,'MJPG',120),dict(preview=dict(enabled=False)),None,dict(width=640,fps=5,view='fov'),[])
        for t in ('SOURCE','PREVIEW','SAVING','MOTION','PROGRAM','FOV'):self.assertIn(t,text)
        args = (dict(name='Test'), (160,100,'MJPG',120), dict(preview=dict(enabled=False)),
                None, dict(width=640,fps=5,view='fov'), [dict(role='camera',path='camera.json')])
        self.assertNotIn('camera.json', self.direct.ui_summary(*args))
        self.assertIn('camera.json', self.direct.ui_summary(*args, verbose=True))


class VideoTests(unittest.TestCase):
    def fake(self,roi=True):
        s=Session.__new__(Session);s.args=SimpleNamespace(width=160,height=100,fps=120,preview=True,preview_fps=10,gui=False,synthetic=True,settings={},fourcc='MJPG',motion_resources={},config_provenance={})
        s.closed=False;s.spatial=Spatial(160,100,settings()['roi'] if roi else None);s.available_fps=None
        s.display_width=SimpleNamespace(value=640);s.display_fps=SimpleNamespace(value=10);s.preview_enabled=SimpleNamespace(value=True)
        s.summary={};s.event=Mock();s.gui=None;s.reader=None;s.owner_generation=1;s.slot=None
        s.gate=SimpleNamespace(state='RECORDING',active=(None,dict(name='record1')),owner_error=None)
        s.readiness=SimpleNamespace(summary=lambda:dict(state='READY'));s.motion=None
        s.camera_program=SimpleNamespace(status=lambda:dict(state='ACTIVE',phase_id='a',phase_generation=2,capture=True))
        s.engine=Mock();s.engine.request.side_effect=lambda p:s.spatial.__dict__.update(preview_mode=p['preview'])
        return s
    def test_runtime_commands_display_only(self):
        s=self.fake();active=s.gate.active
        for text in ('preview width 960','preview fps 5','preview view roi','preview view fov','preview view follow','preview off','preview on','preview status'):
            with patch('sys.stdout',new_callable=io.StringIO):self.assertTrue(preview_command(s,text.split()))
        self.assertIs(s.gate.active,active);self.assertEqual(s.args.fps,120);self.assertEqual(s.spatial.recording_mode,'fov');self.assertEqual(s.owner_generation,1)
    def test_ceiling_preserves_state(self):
        s=self.fake()
        with self.assertRaisesRegex(ValueError,'ceiling'):s.configure_preview_display(fps=15)
        self.assertEqual(s.display_fps.value,10)
    def test_missing_branch_on_rejects(self):
        s=self.fake();s.args.preview=False;s.preview_enabled.value=False
        with self.assertRaisesRegex(RuntimeError,'omitted'):s.set_preview(True)
        self.assertFalse(s.preview_enabled.value)
    def test_roi_missing_preserves_view(self):
        s=self.fake(False)
        with patch('sys.stdout',new_callable=io.StringIO) as out:preview_command(s,['preview','view','roi'])
        self.assertEqual(s.spatial.preview_mode,'follow');s.engine.request.assert_not_called();self.assertIn('ROI unavailable',out.getvalue())
    def test_status_headless_not_branch_off(self):
        s=self.fake();text=display_status(s,verbose=True)
        for t in ('SOURCE','PREVIEW','RECORDING','MOTION','PROGRAM','transport_present: True','headless: True','absent (headless)'):self.assertIn(t,text)
    def test_rate_and_width_do_not_use_engine(self):
        s=self.fake();s.configure_preview_display(width=1280,fps=5);s.engine.request.assert_not_called()
    def test_preview_geometry_height_rejected(self):
        s=self.fake()
        with self.assertRaisesRegex(ValueError,'2160'):s.configure_preview_display(width=3840)
        self.assertEqual(s.display_width.value,640)
    def test_program_busy_view_admission_unchanged(self):
        s=self.fake();s.engine.request.side_effect=RuntimeError('canonical busy')
        with self.assertRaisesRegex(RuntimeError,'busy'):preview_command(s,['preview','view','fov'])
        self.assertEqual(s.spatial.preview_mode,'follow')


class VideoIntegrationTests(unittest.TestCase):
    def test_active_clip_display_commands_preserve_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            a=arguments(['--output',str(Path(tmp)/'session'),'--synthetic','--width','160','--height','100','--fps','60','--preview','on','--preview-fps','15','--startup-warmup-seconds','.02','--analysis','off'])
            a.roi_config=settings()['roi'];s=Session(a)
            try:
                s.open();s.start_recording('record1');s.wait(.2,'record')
                self.assertEqual(s.gate.state,'RECORDING');active=s.gate.active;owner=s.process.pid;ready=s.readiness.summary()
                for cmd in ('preview width 960','preview fps 5','preview view roi','preview view fov','preview view follow','preview off','preview on'):
                    with patch('sys.stdout',new_callable=io.StringIO):preview_command(s,cmd.split())
                    self.assertIs(s.gate.active,active);self.assertEqual(s.process.pid,owner)
                self.assertEqual(s.readiness.summary()['capture_generation'],ready['capture_generation'])
                self.assertFalse(s.gate.records);self.assertEqual(s.spatial.recording_mode,'fov')
                s.wait(.1,'after-display');result=s.stop_recording()
                self.assertEqual(result['session_status'],'completed');self.assertEqual(result['source_fps_requested'],60)
                pts=(s.directory/'record1.pts').read_text().splitlines()
                self.assertEqual(float(pts[1]),0);self.assertEqual(len(pts)-1,result['accepted_packets'])
            finally:s.close()

class DisplayWorkerTests(unittest.TestCase):
    def test_worker_throttles_before_copy_and_resize(self):
        clock=SimpleNamespace(value=0)
        class Stop:
            n=0
            def is_set(self):return self.n>=6
            def wait(self,seconds=None):self.n+=1;clock.value=self.n*.1
        raw=np.zeros((100,160,3),np.uint8).tobytes();slot=Mock()
        slot.newest.side_effect=lambda g:(g+1,raw)
        slot.displayed=SimpleNamespace(value=0);slot.closed=SimpleNamespace(value=False)
        target=SimpleNamespace(value=1280);fps=SimpleNamespace(value=5);counter=SimpleNamespace(value=0)
        view=SimpleNamespace(snapshot=lambda:(20,10,80,60))
        with patch('vrecorder.preview.time.monotonic',side_effect=lambda:clock.value),patch('cv2.namedWindow'),patch('cv2.imshow') as show,patch('cv2.waitKey',return_value=-1),patch('cv2.getWindowProperty',return_value=1),patch('cv2.destroyAllWindows'):
            gui_worker(slot,160,100,Stop(),'none',True,0,100,counter,enabled=SimpleNamespace(value=True),view=view,display_width=target,display_fps=fps)
        self.assertEqual(slot.newest.call_count,3);self.assertEqual(show.call_count,3)
        self.assertEqual(show.call_args.args[1].shape,(960,1280,3));self.assertEqual(counter.value,3)
    def test_headless_worker_never_creates_window(self):
        class Stop:
            n=0
            def is_set(self):return self.n>=1
            def wait(self,*a):self.n+=1
        slot=Mock();slot.newest.return_value=(1,np.zeros((10,10,3),np.uint8).tobytes())
        counter=SimpleNamespace(value=0)
        with patch('cv2.namedWindow') as window:
            gui_worker(slot,10,10,Stop(),'none',False,0,100,counter,display_fps=5)
        window.assert_not_called();self.assertEqual(counter.value,1)


class StatusMatrixTests(unittest.TestCase):
    fake=VideoTests.fake
    def test_status_program_paused(self):
        s=self.fake();s.camera_program.status=lambda:dict(state='PAUSED',phase_id='wait',phase_generation=3,capture=False)
        text=display_status(s);self.assertIn('PAUSED',text);self.assertIn('phase_generation: 3',text)
    def test_status_preview_off(self):
        s=self.fake();s.preview_enabled.value=False
        self.assertIn('enabled: False',display_status(s));self.assertIn('transport_present: True',display_status(s))
    def test_motion_armed_independent(self):
        from camera_shared.motion import MotionConfig
        from vrecorder.motion import MotionWorker
        s=self.fake();s.args.motion_resources={'sample':MotionConfig()};s.motion=MotionWorker(s.args.motion_resources)
        s.motion.producer.binding=('context',());arm=s.motion.producer.binding
        s.configure_preview_display(width=1280,fps=5)
        text=display_status(s,verbose=True)
        self.assertIn('armed: True',text);self.assertIn('480px @5 fps',text);self.assertEqual(s.motion.producer.binding,arm)
    def test_status_roi_fov(self):
        s=self.fake();s.spatial.recording_mode='roi';s.spatial.preview_mode='fov'
        text=display_status(s)
        self.assertIn('effective_view: fov',text);self.assertIn('geometry: 80x60',text)


class AdmissionTests(unittest.TestCase):
    fake=VideoTests.fake
    def test_invalid_view_rejected(self):
        s=self.fake()
        with self.assertRaisesRegex(ValueError,'follow/fov/roi'):preview_command(s,['preview','view','bad'])
        self.assertEqual(s.spatial.preview_mode,'follow')
    def test_bound_roi_resource_rejected(self):
        from vrecorder.session_cli import spatial_command
        s=self.fake();s.camera_program.plan=object();s.load_roi=Mock()
        with self.assertRaisesRegex(RuntimeError,'bound'):spatial_command(s,['roi','load','not-used.json'])
        s.load_roi.assert_not_called()
    def test_source_display_roi_reload_cap(self):
        from vrecorder.session_cli import spatial_command
        import threading
        s=self.fake();s.load_roi=Session.load_roi.__get__(s,Session);s.display_width.value=1280;s.spatial.preview_mode='roi'
        s.engine=SimpleNamespace(cv=threading.Condition(),active=None,pending=[])
        s.gate.lock=threading.RLock();s.gate.state='OPEN_PREVIEW';s.view=Mock()
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'roi.json';p.write_text(json.dumps(create_roi(160,100,20,0,20,100,arbitrary_dimensions=True,adjustment='none')))
            with self.assertRaisesRegex(ValueError,'2160'):spatial_command(s,['roi','load',str(p)])
        self.assertEqual(s.spatial.rectangle,(20,10,80,60));s.view.update.assert_not_called()
    def test_tl_unknown_geometry_defers_roi_view(self):
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'tlcam.json';p.write_text(json.dumps(dict(schema_version='1.0',program='tlcam-usb.py',settings=dict(preview=dict(view='roi')))))
            result=resolve(cwd=t,check_output=False)
        self.assertEqual(result.settings['preview']['view'],'roi');self.assertIn('incomplete',str(result.deferred))

class IndependentFovTests(unittest.TestCase):
    fake=VideoTests.fake
    def test_tall_unused_roi_does_not_block_fov(self):
        s=self.fake();s.spatial=Spatial(160,100,create_roi(160,100,20,0,20,100,arbitrary_dimensions=True,adjustment='none'),preview_mode='fov')
        s.configure_preview_display(width=1280)
        self.assertEqual(s.preview_status()['display_size'],(1280,800))
        with self.assertRaisesRegex(ValueError,'2160'):s.set_preview_mode('roi')
        self.assertEqual(s.spatial.preview_mode,'fov');s.engine.request.assert_not_called()
    def test_tl_tall_unused_roi_fov_available(self):
        s=settings();s['roi']=create_roi(160,100,20,0,20,100,arbitrary_dimensions=True,adjustment='none')
        p=Preview(False,2,width=1280,view='fov');p.configure_display(settings=s)
        with self.assertRaisesRegex(ValueError,'2160'):p.configure_display(view='roi',settings=s)
        self.assertEqual(p.view,'fov')
    def test_geometry_fault_status_does_not_mutate_recording(self):
        s=self.fake();s.spatial=Spatial(160,100,create_roi(160,100,20,0,20,100,arbitrary_dimensions=True,adjustment='none'),recording_mode='roi')
        active=s.gate.active;status=s.preview_status()
        self.assertIn('2160',status['display_fault']);self.assertIsNone(status['display_size']);self.assertIs(s.gate.active,active)
    def test_direct_render_height_fault_isolated(self):
        p=PreviewWindow.__new__(PreviewWindow);p.display_width=1280;p.name='fake';p.display_error=None
        with patch('cv2.imshow') as show,patch('builtins.print') as warn:
            p.show(np.zeros((100,20,3),np.uint8));p.show(np.zeros((100,20,3),np.uint8))
        show.assert_not_called();warn.assert_called_once();self.assertIn('2160',p.display_error)

class MoreVisibilityTests(unittest.TestCase):
    def test_tl_status_keeps_prompt_cycle_and_pause_visibility(self):
        s=settings();m=Scheduler(10);m.completed_cycle=7;m.pauses.add('manual')
        storage=Mock();storage.o=deepcopy(DEFAULTS['output']);storage.last_values={};storage.document={}
        terminal=Mock();clock=Mock();clock.now.return_value=0
        live=LiveControl(m,storage,terminal,Preview(False,2,width=640),s,clock)
        live.snapshot();status=terminal.update.call_args.args[0]
        self.assertEqual(status['Cycle'],7);self.assertIn('enabled: False',status['SAVING'])
    def test_direct_no_roi_fov_pixels_unchanged(self):
        spec=importlib.util.spec_from_file_location('direct_fov',ROOT/'camera-usb.py');d=importlib.util.module_from_spec(spec);spec.loader.exec_module(d)
        raw=np.arange(100*160*3,dtype=np.uint8).reshape(100,160,3);before=raw.copy()
        image=d.display_image(raw,settings(False)['camera']['settings'],None,False)
        np.testing.assert_array_equal(image,before);np.testing.assert_array_equal(raw,before)

class VideoRelativeTests(Fixture):
    def test_relative_roi_preview_available(self):
        path=self.roi(self.wd/'roi.json',relative=True);original=path.read_bytes()
        self.video(self.wd/'video.json',dict(preview=dict(view='roi',width=960,fps=10)))
        with working(self.wd):a,_=configure(parser().parse_args(['--synthetic','--width','200','--height','160']))
        self.assertEqual(a.preview_mode,'roi');self.assertEqual(a.config_provenance['roi']['status'],'RELATIVE_RESOLVED');self.assertEqual(path.read_bytes(),original)
