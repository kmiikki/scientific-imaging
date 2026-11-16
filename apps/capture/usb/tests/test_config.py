from copy import deepcopy
import json
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from tlcam.config import resolve, DEFAULTS, read_json
from capture_common.values import ConfigError
from camera_shared.roi import bounds
from camera_shared.roi_common import create_roi
from camera_shared.camera_common import create_config
from tlcam.cli import parser, overrides, summary
from tlcam.schedule import load_csv

ROOT=Path(__file__).resolve().parents[1]


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)

    def write(self,path,settings,**metadata):
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_text(json.dumps(dict(schema_version='1.0',program='tlcam-usb.py',settings=settings,**metadata)))

    def test_defaults(self):
        r=resolve(cwd=self.root)
        self.assertEqual(r.settings['capture']['interval_s'],2)
        self.assertTrue(r.settings['preview']['enabled'])
        self.assertTrue(r.settings['output']['datetime_dir'])

    def test_cli_rotation_overrides_config_and_preserves_other_transforms(self):
        self.write(self.root/'tlcam.json',{'camera':{'settings':{'transforms':{'rotate':90,'inverse':True}}}})
        args=parser().parse_args(['--rotate','270'])
        r=resolve(cwd=self.root,overrides=overrides(args))
        self.assertEqual(r.settings['camera']['settings']['transforms']['rotate'],270)
        self.assertTrue(r.settings['camera']['settings']['transforms']['inverse'])

    def test_two_week_duration_displays_full_seconds_and_capacity_warning(self):
        r=resolve(cwd=self.root,overrides={'capture':{'duration_s':1209600}})
        out=io.StringIO();summary(r,out)
        self.assertIn('1209600 s (14 d',out.getvalue())
        self.assertIn('number range can stop capture before',out.getvalue())

    def test_malformed_camera_is_config_error(self):
        for cam in (None, [], {'settings':None}):
            with self.subTest(cam=cam),self.assertRaises(ConfigError):
                resolve(cwd=self.root,overrides={'camera':cam})

    def test_disabled_motion_does_not_require_previous(self):
        r=resolve(cwd=self.root,overrides={'detection':{'disabled':True},'schedule':{'events':[{'time_s':0,'action':'motion','value':1,'return':'previous'}]}})
        self.assertTrue(r.warnings)

    def test_ancestor_precedence_and_defining_path(self):
        child=self.root/'child';child.mkdir()
        self.write(self.root/'tlcam.json',{'capture':{'interval_s':4},'output':{'base_dir':'data'}})
        self.write(child/'tlcam.json',{'capture':{'interval_s':1.5}})
        r=resolve(cwd=child)
        self.assertEqual(r.settings['capture']['interval_s'],1.5)
        self.assertEqual(r.settings['output']['base_dir'],str(self.root/'data'))

    def test_explicit_file_does_not_merge_auto_tlconfig(self):
        self.write(self.root/'tlcam.json',{'capture':{'interval_s':99}})
        self.write(self.root/'custom.json',{'capture':{'interval_s':3}})
        r=resolve(cwd=self.root,tlconfig='custom.json')
        self.assertEqual(r.settings['capture']['interval_s'],3)

    def test_history_is_not_replayed_and_force_is_not_inherited(self):
        self.write(self.root/'run.json',{'capture':{'interval_s':2}},
                   history={'timing':[{'interval_s':100}]},session={'force_used':True,'output_dir':'bad'})
        r=resolve(cwd=self.root,tlconfig='run.json')
        self.assertEqual(r.settings['capture']['interval_s'],2)
        self.assertFalse(r.force)
        self.assertEqual(r.settings['output']['base_dir'],str(self.root))

    def test_schedule_does_not_get_hidden_initial_interval(self):
        r=resolve(cwd=self.root,overrides={'schedule':{'events':[{'time_s':10,'action':'interval','value':5}]}})
        self.assertIsNone(r.settings['capture']['interval_s'])

    def test_previous_accepts_cli_interval(self):
        event={'time_s':10,'action':'motion','value':1,'end_s':20,'return':'previous'}
        r=resolve(cwd=self.root,overrides={'capture':{'interval_s':4},'schedule':{'events':[event]}})
        self.assertEqual(r.settings['capture']['interval_s'],4)
        deferred=resolve(cwd=self.root,overrides={'schedule':{'events':[event]}})
        self.assertIsNone(deferred.settings['capture']['interval_s'])

    def test_explicit_null_preserved(self):
        self.write(self.root/'tlcam.json',{'capture':{'interval_s':None}})
        r=resolve(cwd=self.root)
        self.assertIsNone(r.settings['capture']['interval_s'])

    def test_unknown_force_setting_rejected(self):
        with self.assertRaises(ConfigError):resolve(cwd=self.root,overrides={'output':{'force':True}})

    def test_nonfinite_zero_negative_and_boolean_interval_rejected(self):
        for v in (float('inf'),float('nan'),0,-1,True):
            with self.subTest(v=v),self.assertRaises(ConfigError):
                resolve(cwd=self.root,overrides={'capture':{'interval_s':v}})

    def test_unknown_nested_field(self):
        with self.assertRaises(ConfigError):resolve(cwd=self.root,overrides={'capture':{'settle':{'typo':8}}})

    def test_duplicate_json_key(self):
        p=self.root/'x.json';p.write_text('{"a":1,"a":2}')
        with self.assertRaises(ConfigError):read_json(p)

    def test_number_range_checks_any_padding_width(self):
        (self.root/'sample-0000007.jpg').write_bytes(b'old')
        o={'datetime_dir':False,'prefix':'sample-','first_number':2,'digits':4}
        with self.assertRaises(ConfigError):resolve(cwd=self.root,overrides={'output':o})
        r=resolve(cwd=self.root,overrides={'output':o},force=True)
        self.assertTrue(r.force)
        self.assertEqual((self.root/'sample-0000007.jpg').read_bytes(),b'old')

    def test_odd_roi_is_unchanged(self):
        r=create_roi(100,100,10,10,11,13,arbitrary_dimensions=True,adjustment='none')
        before=deepcopy(r)
        self.assertEqual(bounds(r,100,100),(10,10,11,13))
        self.assertEqual(r,before)
        with self.assertRaises(ConfigError):bounds(r,200,200)

    def test_usbcam_import_does_not_copy_still_defaults(self):
        tree=create_config('usb',cameras={'32e4:5234':{'name':'Test','exposure':{'auto':True},'white_balance':{'auto':True}}})
        tree['capture']={'still':{'datetime_dir':False,'digits':2,'start':9},'preview':{'enabled':False}}
        (self.root/'usbcam.json').write_text(json.dumps(tree))
        r=resolve(cwd=self.root)
        self.assertEqual(r.settings['output']['digits'],4)
        self.assertTrue(r.settings['output']['datetime_dir'])
        self.assertEqual(r.settings['camera']['selector']['key'],'32e4:5234')

    def test_explicit_camera_then_cli_wins(self):
        tree=create_config('usb',cameras={'32e4:5234':{'name':'Test','exposure':{'auto':False,'exposure_ms':20}}})
        (self.root/'camera.json').write_text(json.dumps(tree))
        r=resolve(cwd=self.root,camera_file='camera.json',overrides={'camera':{'settings':{'exposure':{'exposure_ms':30}}}})
        self.assertEqual(r.settings['camera']['settings']['exposure']['exposure_ms'],30)

    def test_roi_null_disables_imported_roi(self):
        tree=create_config('usb',cameras={'32e4:5234':{'name':'Test','roi':create_roi(100,100,0,0,10,10),'use_roi':True}})
        (self.root/'usbcam.json').write_text(json.dumps(tree))
        r=resolve(cwd=self.root,overrides={'roi':None})
        self.assertIsNone(r.settings['roi'])

    def test_complete_tlconfig_does_not_need_baseline(self):
        settings={'camera':{'selector':{'key':'32e4:5234'},'settings':{'name':'Test','resolution':{'width':100,'height':100},'stream':{'fourcc':'YUYV','fps':30},'exposure':{'auto':True},'white_balance':{'auto':True}}}}
        self.write(self.root/'tlcam.json',settings)
        (self.root/'usbcam.json').write_text('invalid ignored baseline')
        resolve(cwd=self.root)

    def test_motion_disable_survives_replay(self):
        args=parser().parse_args(['--no-motion'])
        r=resolve(cwd=self.root,overrides=overrides(args))
        self.assertTrue(r.document()['settings']['detection']['disabled'])

    def test_no_interactive_alias_collision(self):
        args=parser().parse_args(['-c','camera.json','-t','tl.json','-w','5000','-n','20','-d','60','-m','-R','128','-B','128','-I','1.5'])
        self.assertEqual((args.camera,args.ct,args.max_frames,args.duration),(Path('camera.json'),5000,20,60))
        self.assertEqual(args.interval,1.5)

    def test_schedule_overlap_and_same_time_stop_resume_rejected(self):
        cases=[
            [{'time_s':0,'action':'motion','value':1,'end_s':10},{'time_s':9,'action':'motion','value':2}],
            [{'time_s':0,'action':'stop'},{'time_s':0,'action':'resume'}]]
        for events in cases:
            with self.subTest(events=events),self.assertRaises(ConfigError):
                resolve(cwd=self.root,overrides={'schedule':{'events':events}})

    def test_csv_clock_mode_matches_editor(self):
        p=self.root/'schedule.csv';p.write_text('time,action,value\n00:00:01,interval,1.5\n2,stop,\n')
        events=load_csv(p)['events']
        self.assertEqual([e['time_s'] for e in events],[1,7200])

    def test_check_does_not_create_output_or_any_files(self):
        self.write(self.root/'tlcam.json',{'output':{'base_dir':'not-created'}})
        before=set(self.root.rglob('*'))
        result=subprocess.run([sys.executable,str(ROOT/'tlcam-usb.py'),'--check'],cwd=self.root,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(set(self.root.rglob('*')),before)
        self.assertIn('19996',result.stdout)

    def test_real_capture_requires_complete_camera_settings(self):
        result=subprocess.run([sys.executable,str(ROOT/'tlcam-usb.py')],cwd=self.root,capture_output=True,text=True)
        self.assertEqual(result.returncode,2)
        self.assertIn('Camera settings are incomplete',result.stderr)

    def test_simulation_is_file_free(self):
        result=subprocess.run([sys.executable,str(ROOT/'tlcam-usb.py'),'--simulate','-I','0.5','--simulate-until','2'],cwd=self.root,capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('simulated_time_s',result.stdout)
        self.assertEqual(list(self.root.iterdir()),[])


if __name__=='__main__':unittest.main()
