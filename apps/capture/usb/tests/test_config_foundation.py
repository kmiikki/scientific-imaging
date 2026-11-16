"""Project-local configs and independent selected ROI resources; no hardware."""
from copy import deepcopy
from contextlib import contextmanager
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from camera_shared.config_discovery import (ConfigError,directories,discover,read_json,camera_tree,select_roi,compatible_roi)
from camera_shared import camera_common as common
from camera_shared.roi_common import create_roi
from tlcam.config import resolve
from vrecorder.session_cli import parser,configure,spatial_command
from vrecorder.config import load_settings
from vrecorder.video_config import load
from vrecorder.spatial import Spatial

ROOT=Path(__file__).resolve().parents[1]
CAMERA={'key':'32e4:5234','name':'Test','device':'/dev/video-test','serial':'123'}

@contextmanager
def working(path):
    prior=Path.cwd();os.chdir(path)
    try:yield
    finally:os.chdir(prior)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.above=Path(self.tmp.name);self.gp=self.above/'gp';self.p=self.gp/'p';self.wd=self.p/'wd';self.wd.mkdir(parents=True)
    def write(self,path,value):
        path.write_text(json.dumps(value));return path
    def camera(self,path,settings=None,**extra):
        doc=common.create_config('usb',defaults={},cameras={CAMERA['key']:{}});doc['cameras'][CAMERA['key']]=settings or {};doc.update(extra)
        return self.write(path,doc)
    def tl(self,path,settings):return self.write(path,dict(schema_version='1.0',program='tlcam-usb.py',settings=settings))
    def video(self,path,settings):return self.write(path,dict(schema_version='1.0',program='vrecorder-usb.py',settings=settings))
    def roi(self,path,*,width=100,height=80,relative=False):
        data=create_roi(width,height,20,10,40,20);data['roi']['relative_enabled']=relative
        return self.write(path,data)


class DiscoveryTests(Fixture):
    def test_exact_three_directories(self):self.assertEqual(directories(self.wd),(self.wd,self.p,self.gp))
    def test_wd_only(self):
        p=self.camera(self.wd/'camera.json');self.assertEqual(discover('camera.json',start=self.wd),[p])
    def test_parent_only(self):
        p=self.camera(self.p/'camera.json');self.assertEqual(discover('camera.json',start=self.wd),[p])
    def test_gp_only(self):
        p=self.camera(self.gp/'camera.json');self.assertEqual(discover('camera.json',start=self.wd),[p])
    def test_all_order(self):
        paths=[self.camera(d/'camera.json') for d in (self.gp,self.p,self.wd)]
        self.assertEqual(discover('camera.json',start=self.wd),paths)
    def test_missing_and_no_above_gp(self):
        self.camera(self.above/'camera.json');self.assertEqual(discover('camera.json',start=self.wd),[])
    def test_explicit_is_overlay(self):
        self.camera(self.gp/'camera.json',{'exposure':{'auto':False,'gain':4}})
        self.camera(self.wd/'custom.json',{'exposure':{'gain':8}})
        tree,records,_=camera_tree(start=self.wd,explicit='custom.json')
        self.assertEqual(tree['cameras'][CAMERA['key']]['exposure'],{'auto':False,'gain':8})
        self.assertEqual(len(records),2)
    def test_legacy_same_level_then_nearer(self):
        self.camera(self.gp/'camera.json',{'exposure':{'gain':4}})
        self.camera(self.wd/'usbcam.json',{'exposure':{'gain':8}})
        self.camera(self.wd/'camera.json',{'exposure':{'gain':12}})
        tree,records,_=camera_tree(start=self.wd)
        self.assertEqual(tree['cameras'][CAMERA['key']]['exposure']['gain'],12)
        self.assertTrue(records[1]['legacy']);self.assertFalse(records[2]['legacy'])
    def test_bad_json_path(self):
        p=self.wd/'camera.json';p.write_text('{')
        with self.assertRaisesRegex(ConfigError,str(p)):camera_tree(start=self.wd)
    def test_duplicate_key(self):
        p=self.wd/'camera.json';p.write_text('{"x":1,"x":2}')
        with self.assertRaisesRegex(ConfigError,'duplicate'):read_json(p)
    def test_nonfinite_and_overflow(self):
        for token in ('NaN','Infinity','1e999'):
            p=self.wd/'a.json';p.write_text('{"v":'+token+'}')
            with self.subTest(token=token),self.assertRaises(ConfigError):read_json(p)
    def test_file_size_cap(self):
        p=self.wd/'a.json';p.write_bytes(b' '*1048577)
        with self.assertRaisesRegex(ConfigError,'exceeds'):read_json(p)
    def test_unknown_camera_field(self):
        self.camera(self.wd/'camera.json',{'video':{}})
        with self.assertRaisesRegex(ConfigError,'video'):camera_tree(start=self.wd)
    def test_bool_number(self):
        self.camera(self.wd/'camera.json',{'stream':{'fps':True}})
        with self.assertRaises(ConfigError):camera_tree(start=self.wd)
    def test_provenance_hash_and_leaf(self):
        self.camera(self.wd/'camera.json',{'exposure':{'gain':4}})
        _,records,fields=camera_tree(start=self.wd)
        self.assertEqual(len(records[0]['sha256']),64)
        self.assertEqual(fields['cameras.32e4:5234.exposure.gain']['path'],str(self.wd/'camera.json'))
    def test_defaults_resolution(self):
        d=common.create_config('usb',defaults={});d['defaults']['resolution']={'width':100,'height':80}
        self.write(self.wd/'camera.json',d)
        self.assertEqual(camera_tree(start=self.wd)[0]['defaults']['resolution']['width'],100)
    def test_awb_gain_exposure_independent(self):
        self.camera(self.gp/'camera.json',{'resolution':{'width':100,'height':80},'white_balance':{'auto':False,'ct_k':4000},'exposure':{'auto':False,'exposure_ms':5,'gain':4}})
        self.camera(self.wd/'camera.json',{'white_balance':{'auto':True}})
        settings=camera_tree(start=self.wd)[0]['cameras'][CAMERA['key']]
        self.assertEqual(settings['exposure']['gain'],4);self.assertEqual(settings['resolution']['width'],100)
        self.assertEqual(settings['white_balance']['ct_k'],4000)
    def test_resolution_does_not_change_wb(self):
        self.camera(self.gp/'camera.json',{'white_balance':{'auto':False,'ct_k':4000}})
        self.camera(self.wd/'camera.json',{'resolution':{'width':100,'height':80}})
        self.assertEqual(camera_tree(start=self.wd)[0]['cameras'][CAMERA['key']]['white_balance']['ct_k'],4000)


class AppConfigTests(Fixture):
    def test_tlcam_camera_base_and_app_override(self):
        self.camera(self.wd/'camera.json',{'resolution':{'width':100,'height':80},'stream':{'fps':30,'fourcc':'MJPG'},'exposure':{'auto':True}})
        self.tl(self.wd/'tlcam.json',{'camera':{'settings':{'stream':{'fps':60}}},'capture':{'interval_s':4},'preview':{'enabled':False}})
        r=resolve(cwd=self.wd);self.assertEqual(r.settings['camera']['settings']['stream']['fps'],60)
        self.assertEqual(r.settings['capture']['interval_s'],4);self.assertFalse(r.settings['preview']['enabled'])
    def test_tlcam_layers_no_above_gp(self):
        self.tl(self.above/'tlcam.json',{'capture':{'interval_s':99}})
        self.tl(self.gp/'tlcam.json',{'capture':{'interval_s':5},'output':{'digits':5}})
        self.tl(self.p/'tlcam.json',{'capture':{'interval_s':4}})
        self.tl(self.wd/'tlcam.json',{'capture':{'interval_s':3}})
        r=resolve(cwd=self.wd);self.assertEqual(r.settings['capture']['interval_s'],3);self.assertEqual(r.settings['output']['digits'],5)
    def test_tlcam_explicit_adds_not_replaces_inheritance(self):
        self.tl(self.gp/'tlcam.json',{'output':{'digits':5}});self.tl(self.wd/'custom.json',{'capture':{'interval_s':3}})
        r=resolve(cwd=self.wd,tlconfig='custom.json');self.assertEqual(r.settings['output']['digits'],5)
    def test_tlcam_path_defining_document(self):
        self.tl(self.gp/'tlcam.json',{'output':{'base_dir':'results'}})
        self.assertEqual(resolve(cwd=self.wd).settings['output']['base_dir'],str(self.gp/'results'))
    def test_tlcam_preview_canonical_alias(self):
        self.tl(self.wd/'tlcam.json',{'preview':{'fps':5,'width':1280,'view':'fov'}})
        r=resolve(cwd=self.wd);self.assertEqual(r.settings['preview']['max_fps'],5);self.assertEqual(r.settings['preview']['width'],1280)
    def test_video_all_layers_and_cli(self):
        self.video(self.gp/'video.json',{'recording':{'fps':120,'view':'fov'},'preview':{'fps':5}})
        self.video(self.p/'video.json',{'recording':{'fps':60}})
        self.video(self.wd/'video.json',{'preview':{'enabled':False,'width':1280}})
        with working(self.wd):
            a,_=configure(parser().parse_args(['--synthetic','--fps','30','--preview','on']))
        self.assertEqual(a.fps,30);self.assertTrue(a.preview);self.assertEqual(a.preview_fps,5);self.assertEqual(a.preview_width,1280)
    def test_video_config_defaults_do_not_override_explicit_default_value(self):
        self.video(self.wd/'video.json',{'preview':{'fps':5}})
        with working(self.wd):a,_=configure(parser().parse_args(['--synthetic','--preview-fps','10']))
        self.assertEqual(a.preview_fps,10)
    def test_video_cli_abbreviation_still_overrides_file(self):
        self.video(self.wd/'video.json',{'preview':{'fps':30}})
        args=parser().parse_args(['--synthetic','--preview-fp','5'])
        with working(self.wd):configured,_=configure(args)
        self.assertEqual(configured.preview_fps,5)
    def test_video_integrity(self):
        self.video(self.wd/'video.json',{'integrity':{'policy':'strict'},'preview':{'view':'fov'}})
        with working(self.wd):a,_=configure(parser().parse_args(['--synthetic']))
        self.assertEqual(a.integrity_policy,'strict');self.assertEqual(a.preview_mode,'fov')
    def test_video_paths_from_gp(self):
        self.video(self.gp/'video.json',{'output':{'directory':'results'},'motion':{'resources':'motion.json'},'recording':{'roi':'region.json'}})
        s,_,_=load(cwd=self.wd)
        self.assertEqual(s['recording']['roi'],str(self.gp/'region.json'));self.assertEqual(s['motion']['resources'],str(self.gp/'motion.json'))
    def test_video_rejects_tlcam_interval(self):
        self.video(self.wd/'video.json',{'capture':{'interval_s':3}})
        with self.assertRaisesRegex(ConfigError,'capture'):load(cwd=self.wd)
    def test_video_bad_bool_fps(self):
        self.video(self.wd/'video.json',{'recording':{'fps':True}})
        with self.assertRaises(ConfigError):load(cwd=self.wd)
    def test_video_partial_source_resolution_layers(self):
        self.camera(self.wd/'camera.json',{'resolution':{'width':100,'height':80},'stream':{'fourcc':'MJPG','fps':30}})
        self.video(self.gp/'video.json',{'camera':{'settings':{'resolution':{'width':200}}}})
        self.video(self.wd/'video.json',{'camera':{'settings':{'resolution':{'height':160}}}})
        args=parser().parse_args([])
        from vrecorder.video_config import apply
        apply(args,cwd=self.wd)
        settings,_=load_settings(CAMERA,args,cwd=self.wd)
        self.assertEqual(settings['resolution'],{'width':200,'height':160})
        self.assertEqual(settings['stream']['fps'],30)
    def test_video_resolution_bool_rejected(self):
        self.video(self.wd/'video.json',{'camera':{'settings':{'resolution':{'width':True}}}})
        with self.assertRaises(ConfigError):load(cwd=self.wd)
    def test_video_camera_config_cli(self):
        self.camera(self.wd/'camera.json',{'stream':{'fps':120,'fourcc':'MJPG'},'resolution':{'width':100,'height':80},'exposure':{'gain':4}})
        args=parser().parse_args(['--gain','8'])
        settings,sources=load_settings(CAMERA,args,cwd=self.wd)
        self.assertEqual(settings['exposure']['gain'],8);self.assertEqual(settings['stream']['fps'],120)
        self.assertEqual(sources,[self.wd/'camera.json'])
    def test_app_files_never_written(self):
        path=self.video(self.wd/'video.json',{'preview':{'fps':5}});before=path.read_bytes()
        with working(self.wd):configure(parser().parse_args(['--synthetic']))
        self.assertEqual(path.read_bytes(),before)


class ROIResourceTests(Fixture):
    def test_no_roi_fov(self):self.assertEqual(select_roi(100,80,start=self.wd).status,'NOT_FOUND')
    def test_exact(self):
        self.roi(self.wd/'roi.json');r=select_roi(100,80,start=self.wd)
        self.assertEqual(r.status,'EXACT');self.assertEqual(r.data['roi']['absolute']['x0'],20)
    def test_relative_opt_in(self):
        self.roi(self.wd/'roi.json',relative=True);r=select_roi(200,160,start=self.wd)
        self.assertEqual(r.status,'RELATIVE_RESOLVED');a=r.data['roi']['absolute']
        self.assertEqual((a['x0'],a['y0'],a['width'],a['height']),(40,20,80,40))
    def test_no_implicit_relative(self):
        self.roi(self.wd/'roi.json');r=select_roi(200,160,start=self.wd)
        self.assertEqual(r.status,'UNAVAILABLE_INCOMPATIBLE');self.assertIsNone(r.data)
    def test_relative_independent_dimensions(self):
        self.roi(self.wd/'roi.json',relative=True);r=select_roi(200,240,start=self.wd)
        self.assertEqual(r.data['roi']['absolute']['height'],60)
    def test_nearest_shadows_parent(self):
        self.roi(self.gp/'roi.json');self.roi(self.wd/'roi.json',width=200,height=160)
        self.assertEqual(select_roi(100,80,start=self.wd).status,'UNAVAILABLE_INCOMPATIBLE')
    def test_invalid_nearest_no_fallback(self):
        self.roi(self.gp/'roi.json');(self.wd/'roi.json').write_text('bad')
        self.assertEqual(select_roi(100,80,start=self.wd).status,'INVALID')
    def test_required_reject(self):
        self.roi(self.wd/'roi.json')
        with self.assertRaises(ConfigError):select_roi(200,160,start=self.wd,required=True)
    def test_invalid_explicit_fails(self):
        path=self.wd/'broken.json';path.write_text('bad')
        with self.assertRaises(ConfigError):select_roi(100,80,start=self.wd,explicit=path,required=True)
    def test_video_alignment_preserved(self):
        r=create_roi(100,80,21,10,40,20);self.write(self.wd/'roi.json',r)
        self.assertEqual(select_roi(100,80,start=self.wd,video=True).status,'UNAVAILABLE_INCOMPATIBLE')
        self.assertEqual(select_roi(100,80,start=self.wd).status,'EXACT')
    def test_no_grow_in_relative(self):
        r=create_roi(100,80,20,10,40,20);r['roi']['relative_enabled']=True
        result=compatible_roi(r,103,83).data
        self.assertEqual(result['roi']['absolute']['width'],41);self.assertFalse(result['selection']['adjusted'])
    def test_explicit_disable_blocks_discovery(self):
        self.roi(self.wd/'roi.json');r=resolve(cwd=self.wd,overrides={'roi':None,'camera':{'settings':{'resolution':{'width':100,'height':80}}}})
        self.assertIsNone(r.settings['roi'])
    def test_tlcam_discovery(self):
        self.roi(self.wd/'roi.json');r=resolve(cwd=self.wd,overrides={'camera':{'settings':{'resolution':{'width':100,'height':80}}}})
        self.assertIsNotNone(r.settings['roi']);self.assertEqual(r.roi_status['status'],'EXACT')
    def test_video_fov_incompatible(self):
        self.roi(self.wd/'roi.json')
        with working(self.wd):a,_=configure(parser().parse_args(['--synthetic','--width','200','--height','160']))
        self.assertIsNone(a.roi_config);self.assertEqual(a.recording_mode,'fov')
    def test_video_toggle_unavailable_ignored(self):
        class Fake:spatial=Spatial(100,80)
        self.assertTrue(spatial_command(Fake(),['recording','roi']));self.assertEqual(Fake.spatial.recording_mode,'fov')
    def test_motion_embedded_roi_never_changed(self):
        motion=create_roi(100,80,0,0,20,20);before=deepcopy(motion)
        self.roi(self.wd/'roi.json');select_roi(100,80,start=self.wd)
        self.assertEqual(motion,before)


class DirectCameraTests(Fixture):
    def setUp(self):
        super().setUp()
        spec=importlib.util.spec_from_file_location('direct_still',ROOT/'camera-usb.py')
        self.app=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.app)
    def test_shared_imports_not_legacy_copies(self):
        self.assertEqual(self.app.usb.__name__,'camera_shared.backends.usb.camera_usb')
        self.assertEqual(self.app.FrameStream.__module__,'camera_shared.backends.usb.camera_capture_usb')
    def test_direct_config_uses_wd_not_output(self):
        settings={'name':'Test','resolution':{'width':100,'height':80},'stream':{'fourcc':'MJPG','fps':30},'exposure':{'auto':True},'white_balance':{'auto':True},'image':{'format':'png','quality':90},'transforms':{'rotate':0,'grayscale':False,'inverse':False}}
        path=self.camera(self.wd/'camera.json',settings)
        doc=json.loads(path.read_text());doc['capture']=deepcopy(self.app.CAPTURE_DEFAULTS);doc['capture']['preview']['enabled']=False;self.write(path,doc)
        args=self.app.parser().parse_args(['--output-dir',str(self.above/'out')])
        controls={'auto_exposure':{'value':3},'white_balance_automatic':{'value':1}}
        modes=[{'width':100,'height':80,'pixel_format':'MJPG','fps':[30]}]
        from camera_shared.camera_session import Reporter
        with working(self.wd),patch.object(self.app.usb,'discover_cameras',return_value=[CAMERA]),patch.object(self.app.usb,'get_controls',return_value=controls),patch.object(self.app.usb,'get_modes',return_value=modes),patch.object(self.app,'requested_controls',return_value=[]),patch('builtins.input',side_effect=AssertionError('no prompt')):
            result=self.app.configure(args,Reporter())
        self.assertEqual(result[2]['resolution']['width'],100);self.assertIsNone(result[3])
        self.assertEqual(result[5][0]['path'],str(path))
    def test_display_fov_without_roi(self):
        import numpy as np
        image=np.arange(24,dtype=np.uint8).reshape(2,4,3)
        np.testing.assert_array_equal(self.app.display_image(image,{'transforms':{}},None,True),image)
    def _save_once(self,use_roi):
        import numpy as np
        import time
        from datetime import datetime
        from camera_shared.camera_session import Reporter
        settings={'name':'Test','resolution':{'width':100,'height':80},'stream':{'fourcc':'MJPG','fps':30},'exposure':{'auto':True},'white_balance':{'auto':True},'image':{'format':'png','quality':90},'transforms':{'rotate':0,'grayscale':False,'inverse':False}}
        path=self.camera(self.wd/'camera.json',settings)
        doc=json.loads(path.read_text());doc['capture']=deepcopy(self.app.CAPTURE_DEFAULTS);doc['capture']['preview']['enabled']=False;self.write(path,doc)
        if use_roi:self.roi(self.wd/'roi.json')
        output=self.wd/'out'
        args=self.app.parser().parse_args(['--once','--output-dir',str(output)]+([] if use_roi else ['--fov']))
        frame=np.arange(80*100*3,dtype=np.uint8).reshape(80,100,3)
        class Stream:
            actual={'width':100,'height':80,'fourcc':'MJPG','fps':30}
            closed=False
            def __init__(self,*a):self.sequence=0
            def get(self,**kw):
                self.sequence+=1
                return self.sequence,time.monotonic(),datetime.now().astimezone(),frame
            def close(self):Stream.closed=True
        controls={'auto_exposure':{'value':3},'white_balance_automatic':{'value':1}}
        modes=[{'width':100,'height':80,'pixel_format':'MJPG','fps':[30]}]
        with working(self.wd),patch.object(self.app.usb,'discover_cameras',return_value=[CAMERA]),patch.object(self.app.usb,'get_controls',return_value=controls),patch.object(self.app.usb,'get_modes',return_value=modes),patch.object(self.app,'requested_controls',return_value=[]),patch.object(self.app,'FrameStream',Stream),patch.object(self.app,'apply_settings',return_value={}),patch.object(self.app,'settle',return_value={}),patch.object(self.app,'read_controls',return_value={}),patch('builtins.input',side_effect=AssertionError('no prompt')):
            report=Reporter()
            try:self.assertEqual(self.app.run(args,report),0)
            finally:report.close()
        from PIL import Image
        image=np.array(Image.open(next(output.glob('*.png'))))[:,:,::-1]
        expected=frame[10:30,20:60] if use_roi else frame
        np.testing.assert_array_equal(image,expected)
        snapshot=json.loads(next(output.glob('usbcam-*.json')).read_text())
        self.assertEqual(snapshot['session']['applied_roi']['enabled'],use_roi)
        self.assertTrue(Stream.closed)
    def test_direct_once_fov_save(self):self._save_once(False)
    def test_direct_once_exact_roi_save(self):self._save_once(True)
