from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from tlcam.config import resolve, camera_complete, document_settings
from tlcam.interactive import setup
from capture_common.prompts import Prompts, choose_index
from capture_common.values import compact_number
from tlcam.display import capture_line
from capture_common.values import nominal_time
from tlcam.cli import main, parser, overrides

CAMERA={'key':'32e4:5234','name':'Test AR0234','device':'/dev/video-test','serial':'1234'}
MODES=[{'width':1920,'height':1200,'pixel_format':'YUYV','fps':[30,60]}]
CONTROLS={'auto_exposure':{'value':1,'menu':{1:'Manual',3:'Aperture'}},
          'exposure_time_absolute':{'value':200,'min':1,'max':10000,'step':1},
          'gain':{'value':128,'min':0,'max':255,'step':1},
          'white_balance_automatic':{'value':0,'min':0,'max':1},
          'white_balance_temperature':{'value':4650,'min':2800,'max':6500,'step':50}}

try:
    import cv2
    HAS_CV=True
except ImportError:
    HAS_CV=False


class DisplayTests(unittest.TestCase):
    def test_compact_numeric_defaults_preserve_useful_precision(self):
        cases=[(0.5,'0.5'),(15.6,'15.6'),(20.0,'20'),(62.5,'62.5'),(125.0,'125'),
               (15.600000000000001,'15.6'),(7.8125,'7.8125'),
               (0.12345678901234566,'0.12345678901234566')]
        for value,expected in cases:
            with self.subTest(value=value):self.assertEqual(compact_number(value),expected)
    def test_exposure_prompt_formats_without_changing_value_or_metadata(self):
        import json
        value=15.600000000000001
        settings={'exposure_ms':value}
        before=json.dumps(settings)
        prompts=[]
        ui=Prompts(settings,read=lambda prompt:(prompts.append(prompt) or ''))
        actual=ui.numeric('exposure_ms','Exposure time (0.1..1000 ms)',20,minimum=.1,maximum=1000)
        self.assertEqual(prompts,['Exposure time (0.1..1000 ms) [15.6]: '])
        self.assertEqual(actual,value)
        self.assertEqual(actual.hex(),value.hex())
        self.assertEqual(json.dumps(settings),before)
    def test_recommended_line_is_after_list_and_before_prompt(self):
        events=[]
        ui=Prompts({},read=lambda prompt:(events.append(('prompt',prompt)) or ''),
                   write=lambda text:events.append(('line',text)))
        items=['640 x 480, YUYV, 30 fps','1920 x 1080, MJPG, 30 fps']
        self.assertEqual(choose_index(ui,'Mode',items,1,show_recommended=True),1)
        self.assertEqual(events[-3:],[('line','  2: '+items[1]),
            ('line','Recommended: 1920 x 1080, MJPG, 30 fps [2]'),
            ('prompt','Mode [1..2, default 2]: ')])
    def test_nominal_duration_uses_correct_hours_and_retains_fraction(self):
        self.assertEqual(nominal_time(19996),'05 h 33 min 16 s')
        self.assertEqual(nominal_time(4998.5),'01 h 23 min 18.5 s')
    def setUp(self):self.row=dict(ts_iso='2026-09-25T00:08:14.000091+03:00',time='90.000086',filename='sample-000046.jpg',latency_s='0.090726881')
    def test_normal_requested_format(self):
        original=deepcopy(self.row)
        self.assertEqual(capture_line(self.row),'2026-09-25T00:08:14.000091 time 90.000086 sample-000046.jpg latency 0.090726881')
        self.assertEqual(self.row,original)
    def test_pretty_requested_format(self):
        self.assertEqual(capture_line(self.row,pretty=True),'2026-09-25 00:08:14.0  time 90.000 sample-000046.jpg  latency 0.091 s')
    def test_pretty_does_not_round_date_into_next_second(self):
        self.row['ts_iso']='2026-09-25T23:59:59.999999+03:00'
        self.assertTrue(capture_line(self.row,pretty=True).startswith('2026-09-25 23:59:59.9'))
    def test_pretty_cli_and_json(self):
        self.assertEqual(overrides(parser().parse_args(['-P']))['terminal'],{'pretty':True})
        self.assertEqual(overrides(parser().parse_args(['--no-pretty']))['terminal'],{'pretty':False})


@unittest.skipUnless(HAS_CV,'OpenCV required for camera setup control helpers')
class SetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.resolved=resolve(cwd=self.root)
        self.prompts=[];self.output=[]
    def tearDown(self):self.tmp.cleanup()
    def perform(self,answers=None,locked=None,modes=MODES):
        answers=answers or {}
        def read(prompt):
            self.prompts.append(prompt)
            if len(self.prompts)>70:raise AssertionError('Unexpected repeated prompts')
            for prefix,value in answers.items():
                if prompt.startswith(prefix):
                    return value.pop(0) if isinstance(value,list) else value
            return ''
        with patch('tlcam.interactive.usb.discover_cameras',return_value=[CAMERA]),patch('tlcam.interactive.usb.get_modes',return_value=modes),patch('tlcam.interactive.usb.get_controls',return_value=deepcopy(CONTROLS)):
            return setup(self.resolved,locked=locked,read=read,write=self.output.append)
    def test_empty_configuration_becomes_complete_without_writes(self):
        r=self.perform()
        self.assertTrue(camera_complete(r.settings))
        self.assertEqual(r.settings['camera']['settings']['exposure'],{'auto':False,'exposure_ms':20.,'gain':128})
        self.assertEqual(r.settings['camera']['settings']['white_balance']['ct_k'],4650)
        self.assertEqual(r.settings['camera']['selector']['serial'],'1234')
        self.assertEqual(r.settings['capture']['interval_s'],2)
        self.assertTrue(r.settings['preview']['enabled'])
        self.assertTrue(any(p.startswith('Preview (y/n) [yes]') for p in self.prompts))
        self.assertFalse(r.settings['capture']['auto_start_capture'])
        self.assertEqual(list(self.root.iterdir()),[])
        self.assertTrue(any('19996' in text for text in self.output))
        self.assertTrue(any('19996 s = 05 h 33 min 16 s' in text for text in self.output))
        self.assertNotIn('_force',r.settings)
        self.assertLess(next(i for i,p in enumerate(self.prompts) if p.startswith('Interval')),
                        next(i for i,p in enumerate(self.prompts) if p.startswith('Number of digits')))
        self.assertTrue(any(p.startswith('Accept timing and numbering (y/n) [yes]') for p in self.prompts))
    def test_default_mode_resolution_wins_over_higher_fps(self):
        modes=[{'width':640,'height':480,'pixel_format':'YUYV','fps':[30,120]},
               {'width':1920,'height':1080,'pixel_format':'MJPG','fps':[30]}]
        r=self.perform(modes=modes)
        cs=r.settings['camera']['settings']
        self.assertEqual(cs['resolution'],{'width':1920,'height':1080})
        self.assertEqual(cs['stream'],{'fourcc':'MJPG','fps':30})
        self.assertIn('Mode [1..3, default 3]: ',self.prompts)
        self.assertIn('Recommended: 1920 x 1080, MJPG, 30 fps [3]',self.output)
    def test_default_mode_uses_pixel_area_not_width(self):
        modes=[{'width':1920,'height':1080,'pixel_format':'MJPG','fps':[60]},
               {'width':1600,'height':1600,'pixel_format':'YUYV','fps':[10]}]
        r=self.perform(modes=modes)
        self.assertEqual(r.settings['camera']['settings']['resolution'],{'width':1600,'height':1600})
    def test_default_mode_highest_fps_wins_before_format_preference(self):
        modes=[{'width':1920,'height':1080,'pixel_format':'MJPG','fps':[30]},
               {'width':1920,'height':1080,'pixel_format':'YUYV','fps':[10,60]}]
        r=self.perform(modes=modes)
        self.assertEqual(r.settings['camera']['settings']['stream'],{'fourcc':'YUYV','fps':60})
    def test_default_mode_format_preference(self):
        variants=[(['M420','YUYV','MJPG'],'MJPG'),(['MJPG','YUYV','M420'],'MJPG'),
                  (['M420','YUYV'],'YUYV'),(['ZZZZ','M420'],'M420')]
        for formats,expected in variants:
            with self.subTest(formats=formats):
                self.resolved=resolve(cwd=self.root);self.prompts.clear()
                modes=[{'width':1920,'height':1080,'pixel_format':fmt,'fps':[30]} for fmt in formats]
                r=self.perform(modes=modes)
                self.assertEqual(r.settings['camera']['settings']['stream']['fourcc'],expected)
    def test_default_mode_complete_tie_keeps_list_order(self):
        for formats in (['ABCD','ZZZZ'],['ZZZZ','ABCD']):
            with self.subTest(formats=formats):
                self.resolved=resolve(cwd=self.root);self.prompts.clear()
                modes=[{'width':1920,'height':1080,'pixel_format':fmt,'fps':[30]} for fmt in formats]
                r=self.perform(modes=modes)
                self.assertEqual(r.settings['camera']['settings']['stream']['fourcc'],formats[0])
    def test_manual_selection_retains_every_mode_and_original_numbering(self):
        modes=[{'width':640,'height':480,'pixel_format':'M420','fps':[30]},
               {'width':1920,'height':1080,'pixel_format':'MJPG','fps':[30]},
               {'width':1280,'height':720,'pixel_format':'YUYV','fps':[60]}]
        expected=[(640,480,'M420',30),(1920,1080,'MJPG',30),(1280,720,'YUYV',60)]
        original=deepcopy(modes)
        for index,(w,h,fmt,fps) in enumerate(expected,1):
            with self.subTest(index=index):
                self.resolved=resolve(cwd=self.root);self.prompts.clear()
                r=self.perform({'Mode':str(index)},modes=modes)
                cs=r.settings['camera']['settings']
                self.assertEqual(cs['resolution'],{'width':w,'height':h})
                self.assertEqual(cs['stream'],{'fourcc':fmt,'fps':fps})
        self.assertEqual(modes,original)
        self.assertIn('  1: 640 x 480, M420, 30 fps',self.output)
        self.assertIn('  2: 1920 x 1080, MJPG, 30 fps',self.output)
        self.assertIn('  3: 1280 x 720, YUYV, 60 fps',self.output)
        self.assertIn('Recommended: 1920 x 1080, MJPG, 30 fps [2]',self.output)
    def test_existing_configured_mode_remains_default(self):
        self.resolved.settings['camera']['settings'].update(
            resolution={'width':640,'height':480},stream={'fourcc':'YUYV','fps':30})
        modes=[{'width':1920,'height':1080,'pixel_format':'MJPG','fps':[30]},
               {'width':640,'height':480,'pixel_format':'YUYV','fps':[30]}]
        r=self.perform(modes=modes)
        self.assertEqual(r.settings['camera']['settings']['resolution'],{'width':640,'height':480})
        self.assertIn('Mode [1..2, default 2]: ',self.prompts)
        self.assertIn('Recommended: 640 x 480, YUYV, 30 fps [2]',self.output)
    def test_auto_setup_uses_same_default_ranking(self):
        modes=[{'width':640,'height':480,'pixel_format':'YUYV','fps':[30]},
               {'width':1920,'height':1080,'pixel_format':'MJPG','fps':[30]}]
        r=self.perform({'Setup mode':'auto'},modes=modes)
        self.assertEqual(r.settings['camera']['settings']['resolution'],{'width':1920,'height':1080})
        self.assertEqual(r.settings['camera']['settings']['stream'],{'fourcc':'MJPG','fps':30})
        self.assertEqual(len(self.prompts),2)
    def test_empty_or_unusable_mode_list_retains_explicit_entry_fallback(self):
        for modes in ([],[{'width':1920,'height':1080}],
                      [{'width':1920,'height':1080,'pixel_format':'MJPG'}],
                      [{'width':1920,'height':1080,'pixel_format':'MJPG','fps':[]}]):
            with self.subTest(modes=modes):
                self.resolved=resolve(cwd=self.root);self.prompts.clear()
                r=self.perform({'Width':'1280','Height':'720','FourCC':'MJPG','Stream FPS':'15'},modes=modes)
                self.assertEqual(r.settings['camera']['settings']['resolution'],{'width':1280,'height':720})
                self.assertEqual(r.settings['camera']['settings']['stream'],{'fourcc':'MJPG','fps':15})
        self.assertIn('Mode list unavailable. Enter an explicit mode; the camera will verify it before capture.',self.output)
    def test_recommended_mode_57_preserves_165_entry_numbering(self):
        # Synthetic enumeration with the requested LifeCam example at position 57.
        modes=[{'width':640+2*i,'height':480,'pixel_format':'YUYV','fps':[30]} for i in range(56)]
        modes.append({'width':1920,'height':1080,'pixel_format':'MJPG','fps':[30]})
        modes.extend({'width':800+2*i,'height':600,'pixel_format':'M420','fps':[30]} for i in range(108))
        r=self.perform(modes=modes)
        self.assertIn('Mode [1..165, default 57]: ',self.prompts)
        self.assertIn('  57: 1920 x 1080, MJPG, 30 fps',self.output)
        self.assertIn('Recommended: 1920 x 1080, MJPG, 30 fps [57]',self.output)
        self.assertEqual(r.settings['camera']['settings']['stream'],{'fourcc':'MJPG','fps':30})
    def test_manual_timing_rejection_reasks_and_recalculates(self):
        r=self.perform({'Interval':['2','4'],'Number of digits':['5','6'],
                        'Accept timing and numbering (y/n)':['n','y']})
        self.assertEqual(r.settings['capture']['interval_s'],4)
        self.assertEqual(r.settings['output']['digits'],6)
        self.assertTrue(any('199996 s =' in line for line in self.output))
        self.assertTrue(any('3999992 s =' in line for line in self.output))
        self.assertNotIn('_accept_timing',r.settings)
    def test_auto_setup_asks_only_camera_and_mode_uses_automatic_controls(self):
        r=self.perform({'Setup mode':'auto'})
        self.assertEqual(len(self.prompts),2,self.prompts)
        self.assertEqual(r.settings['camera']['settings']['exposure'],{'auto':True})
        self.assertEqual(r.settings['camera']['settings']['white_balance'],{'auto':True})
        self.assertEqual(r.settings['capture']['interval_s'],2)
        self.assertEqual(r.settings['output']['digits'],4)
        self.assertFalse(r.settings['capture']['auto_start_capture'])
        self.assertTrue(r.settings['preview']['enabled'])
    def test_auto_setup_respects_explicit_cli_and_config_schedule(self):
        locked={'camera':{'settings':{'exposure':{'auto':False,'exposure_ms':20},
                                        'white_balance':{'auto':False,'manual_mode':'ct','ct_k':4650}}}}
        self.resolved=resolve(cwd=self.root,overrides=locked)
        self.resolved.settings['schedule']={'events':[{'time_s':5,'action':'interval','value':4}]}
        self.resolved.settings['capture']['interval_s']=None
        r=self.perform({'Setup mode':'auto'},locked=locked)
        self.assertEqual(len(self.prompts),2)
        self.assertFalse(r.settings['camera']['settings']['exposure']['auto'])
        self.assertFalse(r.settings['camera']['settings']['white_balance']['auto'])
        self.assertEqual(r.settings['schedule']['events'][0]['value'],4)
    def test_cli_explicit_values_are_not_reasked_or_changed(self):
        locked={'capture':{'interval_s':.5,'auto_start_capture':True},'terminal':{'pretty':True},'camera':{'settings':{'stream':{'fps':60}}}}
        self.resolved=resolve(cwd=self.root,overrides=locked)
        r=self.perform(locked=locked)
        self.assertEqual(r.settings['capture']['interval_s'],.5)
        self.assertTrue(r.settings['terminal']['pretty'])
        self.assertEqual(r.settings['camera']['settings']['stream']['fps'],60)
        self.assertFalse(any(p.startswith('Interval') for p in self.prompts))
    def test_invalid_and_nonfinite_input_reprompts(self):
        r=self.perform({'Interval':['nan','0','0.5'],'Color temperature':['4625','4650']})
        self.assertEqual(r.settings['capture']['interval_s'],.5)
        self.assertTrue(any('step 50' in text for text in self.output))
    def test_duration_is_shown_in_seconds_and_human_time(self):
        self.perform({'Requested duration':'1209600','Number of digits':'6'})
        self.assertTrue(any('1209600 s (14 d' in text for text in self.output))
    def test_duration_exceeding_number_capacity_is_flagged_before_acceptance(self):
        self.perform({'Requested duration':'20000'})
        warning=next(i for i,text in enumerate(self.output) if 'Warning: requested duration exceeds' in text)
        self.assertTrue(any(p.startswith('Accept timing and numbering') for p in self.prompts))
        self.assertLess(warning,len(self.output)-1)
    def test_fractional_interval_capacity_keeps_fractional_seconds(self):
        self.perform({'Interval':'0.5','First image number':'2'})
        self.assertTrue(any('4998.5 s =' in text for text in self.output))
    def test_conflicting_images_default_to_no_force(self):
        self.resolved.settings['output']['datetime_dir']=False
        (self.root/'0001.jpg').write_bytes(b'old')
        with self.assertRaisesRegex(ValueError,'protected'):self.perform()
        self.assertEqual((self.root/'0001.jpg').read_bytes(),b'old')
        self.assertFalse(self.resolved.force)
    def test_explicit_force_answer_is_invocation_only(self):
        self.resolved.settings['output']['datetime_dir']=False
        (self.root/'0001.jpg').write_bytes(b'old')
        r=self.perform({'Overwrite existing':'y'})
        self.assertTrue(r.force)
        self.assertNotIn('force',r.document()['settings'])
        self.assertEqual((self.root/'0001.jpg').read_bytes(),b'old')
    def test_config_auto_start_preserved(self):
        self.resolved.settings['capture']['auto_start_capture']=True
        r=self.perform()
        self.assertTrue(r.settings['capture']['auto_start_capture'])
    def test_keyboard_interrupt_creates_no_session(self):
        with patch('tlcam.interactive.usb.discover_cameras',return_value=[CAMERA]):
            with self.assertRaises(KeyboardInterrupt):
                setup(self.resolved,read=lambda _:(_ for _ in ()).throw(KeyboardInterrupt()),write=lambda *_:None)
        self.assertEqual(list(self.root.iterdir()),[])


class DispatchTests(unittest.TestCase):
    def test_empty_camera_in_terminal_dispatches_to_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=resolve(cwd=tmp)
            with patch('tlcam.cli.resolve',return_value=r),patch('tlcam.cli.sys.stdin.isatty',return_value=True),patch('tlcam.interactive.setup',return_value=r) as wizard,patch('tlcam.runtime.run',return_value=0):
                self.assertEqual(main([]),0)
                wizard.assert_called_once()
    def test_complete_camera_does_not_open_settings_wizard(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=resolve(cwd=tmp,overrides={'camera':{'settings':{'resolution':{'width':16,'height':12},'stream':{'fourcc':'YUYV','fps':30},'exposure':{'auto':True},'white_balance':{'auto':True}}}})
            with patch('tlcam.cli.resolve',return_value=r),patch('tlcam.cli.sys.stdin.isatty',return_value=True),patch('tlcam.interactive.setup') as wizard,patch('tlcam.runtime.run',return_value=0):
                self.assertEqual(main([]),0)
                wizard.assert_not_called()
    def test_check_never_dispatches_to_setup(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=resolve(cwd=tmp)
            with patch('tlcam.cli.resolve',return_value=r),patch('tlcam.cli.sys.stdin.isatty',return_value=True),patch('tlcam.interactive.setup') as wizard:
                self.assertEqual(main(['--check']),0)
                wizard.assert_not_called()

if __name__=='__main__':unittest.main()
