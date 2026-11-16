"""Schedule format/editor boundary and regression cases from editor v1.12/1.14."""
import contextlib
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from capture_common.schedule import model, csvio, semantics, editor, terminal_ui
from capture_common.values import ConfigError
from tlcam.schedule import load_csv


class ScheduleModelTests(unittest.TestCase):
    def setUp(self):
        self.config=model.ScheduleConfig()

    def test_existing_format_detection(self):
        for action,expected in [('interval',('timelapse','interval')),
                                ('fps',('video','fps')),('frame_ms',('video','frame_ms'))]:
            with self.subTest(action=action):
                self.assertEqual(model.detect_schedule_format([{'action':action}]),expected)
        self.assertEqual(model.detect_schedule_format([]),(None,None))
        self.assertEqual(model.detect_schedule_format([{'action':'motion'}]),(None,None))

    def test_mixed_formats_rejected(self):
        for actions in [('interval','fps'),('interval','frame_ms'),('fps','frame_ms')]:
            with self.subTest(actions=actions),self.assertRaisesRegex(ValueError,'mixed'):
                model.detect_schedule_format([{'action':a} for a in actions])

    def test_clock_compact_and_end_detection(self):
        self.assertEqual(model.parse_clock_time('2'),7200)
        self.assertEqual(model.normalize_clock_time('2:3'),'02:03:00')
        self.assertEqual(model.detect_time_mode([{'time':'2'},{'time':'00:30:00'}]),'clock')
        self.assertEqual(model.detect_time_mode([{'time':'2','action':'motion','end':'00:30:00'}]),'clock')
        self.assertIsNone(model.detect_time_mode([]))

    def test_stable_sort_preserves_equal_time_order_and_invalid_rows(self):
        rows=[{'time':'3','action':'stop'},{'time':'1','action':'interval'},
              {'time':'1','action':'motion'},{'time':'','action':'resume'}]
        model.sort_rows_by_time(rows,self.config)
        self.assertEqual([r['action'] for r in rows],['interval','motion','stop','resume'])

    def test_adjacent_motion_windows_and_normal_overrides(self):
        rows=[{'time':'0','action':'interval','value':'10'},
              {'time':'20','action':'motion','value':'5','end':'40','return':'previous'},
              {'time':'40','action':'motion','value':'2','end':'60','return':'previous'}]
        self.assertEqual(model.validate_schedule(rows,self.config),[])
        self.assertEqual(model.validate_schedule([{'time':'3','action':'interval','value':'10'},
                                                  {'time':'4','action':'interval','value':'2'}],self.config),[])

    def test_open_motion_overlap_keeps_v1_14_diagnostic(self):
        rows=[{'time':'0','action':'interval','value':'10'},
              {'time':'20','action':'motion','value':'5'},
              {'time':'40','action':'motion','value':'2'}]
        errors=model.validate_schedule(rows,self.config)
        self.assertTrue(any('motion rows 2 and 3 overlap' in e for e in errors))
        self.assertTrue(any('no End' in e for e in errors))

    def test_previous_requires_normal_in_editor_but_same_time_is_valid(self):
        motion={'time':'100','action':'motion','value':'2','end':'200','return':'previous'}
        self.assertTrue(model.validate_schedule([motion],self.config))
        self.assertEqual(model.validate_schedule([{'time':'100','action':'interval','value':'10'},motion],self.config),[])

    def test_duplicate_normal_events_rejected(self):
        rows=[{'time':'0','action':'interval','value':'10'},
              {'time':'0','action':'interval','value':'2'}]
        self.assertTrue(any('duplicate' in e for e in model.validate_schedule(rows,self.config)))

    def test_semantics_describe_segments_without_runtime(self):
        tl=semantics.event_semantics({'action':'interval'},self.config)
        self.assertTrue(tl['capture_immediately']);self.assertFalse(tl['new_video_segment'])
        video=model.ScheduleConfig(kind='video',value_mode='fps')
        for action in ('fps','frame_ms'):
            video.value_mode=action
            event=semantics.event_semantics({'action':action},video)
            self.assertTrue(event['new_video_segment']);self.assertFalse(event['capture_immediately'])
        motion=semantics.event_semantics({'action':'motion','return':'previous'},video)
        self.assertTrue(motion['hold_from_last_motion'])
        self.assertTrue(motion['new_video_segment_on_rate_change'])
        self.assertEqual(motion['return_mode'],'previous')


class ScheduleCSVTests(unittest.TestCase):
    def test_editor_roundtrip_sort_and_motion_fields(self):
        rows=[{'time':'20','action':'motion','value':'2','end':'40','hold':'5','return':'previous'},
              {'time':'0','action':'interval','value':'10'}]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'schedule.csv';csvio.save_schedule(path,rows,model.ScheduleConfig())
            self.assertEqual(path.read_text().splitlines()[0],'time,action,value,end,hold,return')
            self.assertEqual(csvio.load_schedule(path),[rows[1],rows[0]])
            self.assertEqual(rows[0]['time'],'20')

    def test_editor_csv_runs_in_tlcam_with_identical_events(self):
        rows=[{'time':'00:00:00','action':'interval','value':'10'},
              {'time':'00:00:20','action':'motion','value':'2','end':'00:00:40','hold':'5','return':'previous'}]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'schedule.csv'
            csvio.save_schedule(path,rows,model.ScheduleConfig(time_mode='clock'))
            self.assertEqual(load_csv(path),{'events':[
                {'time_s':0.0,'action':'interval','value':10.0},
                {'time_s':20.0,'action':'motion','value':2.0,'end_s':40.0,'hold_s':5.0,'return':'previous'}]})

    def test_runtime_settle_remains_application_specific(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'schedule.csv';path.write_text('time,action,value\n2,runtime_settle,off\n')
            self.assertEqual(load_csv(path),{'events':[{'time_s':2.0,'action':'runtime_settle','value':False}]})
            self.assertTrue(model.validate_schedule(csvio.load_schedule(path),model.ScheduleConfig()))

    def test_strict_runtime_columns_and_permissive_editor_import_unchanged(self):
        for content in ['time,time,action,value\n0,0,interval,2\n',
                        'time,action,value,unknown\n0,interval,2,x\n',
                        'time,action,value\n0,interval,2,extra\n','']:
            with tempfile.TemporaryDirectory() as tmp,self.subTest(content=content):
                path=Path(tmp)/'s.csv';path.write_text(content)
                with self.assertRaises(ConfigError):csvio.load_runtime_rows(path)
                csvio.load_schedule(path)  # editor still allows repair of malformed input

    def test_bom_uppercase_runtime_columns_and_empty_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'s.csv';path.write_text('\ufeffTIME,ACTION,VALUE\n,,\n0,interval,2\n')
            self.assertEqual(load_csv(path),{'events':[{'time_s':0.0,'action':'interval','value':2.0}]})


class ScheduleEditorTests(unittest.TestCase):
    def test_supported_module_help_without_camera_dependencies(self):
        script='''
import importlib.abc, runpy, sys
class Block(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('tlcam','vrecorder','camera_shared','cv2','numpy','scipy'):
            raise AssertionError('Unexpected dependency: '+fullname)
sys.meta_path.insert(0,Block())
sys.argv=['editor','--help']
runpy.run_module('capture_common.schedule.editor',run_name='__main__')
'''
        result=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertIn('--value-mode',result.stdout)
        self.assertIn('python -m capture_common.schedule.editor',result.stdout)

    def test_editor_file_auto_detection_and_time_sort(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'s.csv';path.write_text('time,action,value\n00:00:20,fps,200\n00:00:00,fps,30\n')
            with patch.object(editor,'edit_schedule',return_value='edited') as edit:
                self.assertEqual(editor.edit_schedule_file(str(path)),'edited')
            self.assertEqual(edit.call_args.kwargs['config'],model.ScheduleConfig(kind='video',time_mode='clock',value_mode='fps'))
            self.assertEqual(edit.call_args.args[0][0]['value'],'30')

    def test_editor_ctrl_s_saves_and_always_restores_screen(self):
        rows=[{'time':'0','action':'interval','value':'2'}]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'s.csv'
            with patch.object(editor,'enter_screen'),patch.object(editor,'leave_screen') as leave,patch.object(editor,'_draw',return_value=(model.BASE_FIELDS,10)),patch.object(editor,'read_key',side_effect=[terminal_ui.Key('CTRL_S'),terminal_ui.Key('ESC')]):
                result=editor.edit_schedule(rows,filename=str(path))
            self.assertTrue(result.saved);self.assertEqual(csvio.load_schedule(path),rows);leave.assert_called_once()

    def test_editor_restores_screen_on_exception(self):
        with patch.object(editor,'enter_screen'),patch.object(editor,'leave_screen') as leave,patch.object(editor,'_draw',side_effect=OSError('terminal failed')):
            with self.assertRaises(OSError):editor.edit_schedule()
        leave.assert_called_once()

    def test_invalid_schedule_cannot_be_saved(self):
        rows=[{'time':'0','action':'interval','value':'0'}]
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'s.csv'
            with patch.object(editor,'enter_screen'),patch.object(editor,'leave_screen'),patch.object(editor,'_draw',return_value=(model.BASE_FIELDS,10)),patch.object(editor,'read_key',side_effect=[terminal_ui.Key('CTRL_S'),terminal_ui.Key('ESC')]):
                result=editor.edit_schedule(rows,filename=str(path))
            self.assertFalse(result.saved);self.assertFalse(path.exists())

    def test_cli_conflicting_format_rejected_before_editor(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'s.csv';path.write_text('time,action,value\n0,fps,30\n')
            args=editor.build_parser().parse_args([str(path),'--kind','timelapse'])
            with contextlib.redirect_stderr(io.StringIO()),self.assertRaises(SystemExit) as error:
                editor.resolve_config(args,editor.build_parser())
            self.assertEqual(error.exception.code,2)


if __name__=='__main__':unittest.main()
