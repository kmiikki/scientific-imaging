import ast
from dataclasses import FrozenInstanceError
from fractions import Fraction
from pathlib import Path
import unittest
from camera_program_support import document,compile_doc
from capture_common.program import parse_program
import json


class ModelTests(unittest.TestCase):
    def test_domain_immutable(self):
        p=parse_program(json.dumps(document()))
        with self.assertRaises(FrozenInstanceError):p.capture_domain='timelapse'
    def test_nested_settings_immutable(self):
        p=compile_doc(document())
        with self.assertRaises(TypeError):p.phases[0].entry_settings['fps']=30
    def test_input_not_mutated(self):
        d=document();before=json.dumps(d);compile_doc(d);self.assertEqual(json.dumps(d),before)
    def test_no_runtime_entities(self):
        import capture_common.program as p
        for name in ('TriggerOccurrence','ApplyReceipt','Coordinator','start','execute'):self.assertFalse(hasattr(p,name))
    def test_no_app_or_legacy_imports(self):
        import capture_common.program as p
        for file in Path(p.__file__).parent.glob('*.py'):
            for n in ast.walk(ast.parse(file.read_text())):
                names=[a.name for a in n.names] if isinstance(n,ast.Import) else [n.module or ''] if isinstance(n,ast.ImportFrom) else []
                for name in names:
                    self.assertFalse(name.startswith(('tlcam','vrecorder','camera_shared','capture_common.schedule')), (file,name))
    def test_indefinite_phase_has_no_implicit_next(self):
        self.assertEqual(compile_doc(document()).phases[0].transitions,())
    def test_metadata_deeply_frozen(self):
        d=document();d['metadata']={'nested':{'items':[1,2]}};p=parse_program(json.dumps(d))
        with self.assertRaises(TypeError):p.metadata['nested']['items'][0]=3
    def test_time_is_exact_rational(self):
        d=document();d['phases'][0]['transitions']=[dict(id='end',to=None,priority=0,when={'after_s':0.1})]
        self.assertEqual(compile_doc(d).phases[0].transitions[0].when['after_s'],Fraction(1,10))
