"""Camera-independent helpers retain their prior behavior after relocation."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from capture_common.files import path_text, read_json
from capture_common.logfile import Reporter
from capture_common.prompts import Prompts, choose_index
from capture_common.values import ConfigError, compact_number


class CommonHelperTests(unittest.TestCase):
    def test_original_imports_refer_to_same_implementation(self):
        from camera_shared import camera_session
        from tlcam import interactive, config
        self.assertIs(camera_session.Reporter,Reporter)
        self.assertIs(camera_session.path_text,path_text)
        self.assertIs(interactive.Prompts,Prompts)
        self.assertIs(interactive.compact_number,compact_number)
        self.assertIs(config.read_json,read_json)

    def test_json_duplicate_nonfinite_and_bom_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'c.json'
            path.write_text('\ufeff{"value":2}')
            self.assertEqual(read_json(path),{'value':2})
            for content in ['{"v":1,"v":2}','{"v":NaN}','{"v":Infinity}']:
                path.write_text(content)
                with self.assertRaises(ConfigError):read_json(path)

    def test_reporter_relative_paths_and_buffered_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp);source=base/'source.json';log=base/'capture.log'
            reporter=Reporter(base=base)
            self.assertEqual(reporter.path(source),'source.json')
            with patch('sys.stdout',io.StringIO()):
                reporter.write(f'Config: {source}')
                reporter.attach(log);reporter.write('Ready');reporter.close()
            self.assertEqual(log.read_text(),'Config: source.json\nReady\n')
            self.assertEqual(path_text(source,base,absolute=True),str(source))

    def test_generic_prompt_retains_original_default_precision(self):
        value=15.600000000000001;messages=[]
        prompt=Prompts({'value':value},read=lambda s:(messages.append(s) or ''))
        self.assertEqual(prompt.numeric('value','Value',0),value)
        self.assertEqual(messages,['Value [15.6]: '])

    def test_generic_choice_allows_nondefault(self):
        prompt=Prompts({},read=lambda text:'1')
        self.assertEqual(choose_index(prompt,'Mode',['low','high'],1),0)


if __name__=='__main__':unittest.main()
